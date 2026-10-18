"""Budget (Guardian 2, Part 4): categories, monthly envelopes and the budget check every purchase goes through.

Categories (fixed): groceries, dining, shopping, subscriptions, gifts, travel, utilities, health, entertainment,
kids, transport, gift_cards, crypto, money_transfer, other.

How a purchase gets its category (`categorize(merchant, items)`, rules only, no I/O beyond a cached file read):
  1. anything that looks like a gift card, crypto or a money transfer — in the items, the merchant category code
     or the shop's name — wins, because those are the payments scammers ask for (risk first);
  2. the merchant category code (MCC) from the bundled table `data/mcc_categories.json` (the public ISO 18245
     code list: common codes plus the range structure);
  3. hints from the shop's web address or name ("kroger" -> groceries, "doordash" -> dining ...);
  4. the items' own categories (the most common one);
  5. the advisor's guess for this merchant, when one was made earlier (`guess_category`, async, cached);
  6. otherwise "other".

Envelopes: a monthly limit per category, for one member (a device id) or for the whole household
(`member: "household"`), with optional rollover (last month's unspent amount is added once, never compounded).
`check(store, member, category, amount)` -> {envelope, spent, limit, after, level_hint, scope, estimated}:
level_hint is "notify" from 80 % of the limit, "confirm" over 100 %, "family" over 120 % for an elder, a teen or
a child (an adult or caregiver stays at "confirm").

Where the spent amount comes from:
  * approved purchases (purchases.py, the exact amount),
  * extra spend rows other modules record with `record_spend(...)` (card authorizations that did not come through
    an approval, for example),
  * money-watch events from the phone's bank / shop notifications: purchases, gift cards and money sent out. Those
    only carry an amount bucket, so they count at the bucket's midpoint and are marked estimated; an event within
    15 minutes of an approved purchase whose amount fits the bucket is the same purchase and is not counted twice.

Privacy: budgeting needs amounts and merchant names. What is kept: envelope limits, the extra spend rows
(member, category, amount, source) and the advisor's per-merchant category guesses. Purchase records themselves
live in purchases.py (13 months).

Routes (bearer device token, or the admin session):
    GET  /api/f/budget?member=            {month, member, scope, envelopes: [{category, limit, spent, remaining, projected,
                                           rollover, rollover_amount, estimated, scope}], total: {limit, spent, remaining,
                                           projected}, unbudgeted: [{category, spent}], categories}
    POST /api/f/budget                    {member?, category, limit, rollover?}  (limit 0 or null removes the envelope)
    GET  /api/f/budget/insights?member=   {member, day, insights: [str], source: "advisor"|"rules", cached}
    POST /api/f/budget/suggest            {member?} -> {member, suggestions: [{category, limit, average, why}], source, days}

Optional deps (each tolerated missing):
    advisor_budget_insights(member, facts) -> [str] | {insights: [str]}     (sync or async; 6 s budget)
    advisor_budget_suggest(member, history) -> [{category, limit, why?}]    (sync or async; 6 s budget)
    advisor_categorize(merchant, items) -> category                          (sync or async; 4 s budget)
    When those are absent, the advisor module itself is tried (functions of the same names without the
    `advisor_` prefix: budget_insights / budget_suggest / categorize, called with (store, deps, ...)).
"""
from __future__ import annotations

import asyncio
import calendar
import datetime as dt
import importlib
import json
import logging
import math
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from fastapi import Body, Depends, HTTPException

from .common import call, device_or_admin, household_for

log = logging.getLogger("guardian.features.budget")

SCHEMA = """
CREATE TABLE IF NOT EXISTS budget_envelopes (
    scope TEXT NOT NULL, household TEXT NOT NULL, category TEXT NOT NULL, limit_amt REAL NOT NULL,
    rollover INTEGER NOT NULL DEFAULT 0, updated INTEGER NOT NULL, updated_by TEXT,
    PRIMARY KEY (scope, category));
CREATE TABLE IF NOT EXISTS budget_spend (
    id INTEGER PRIMARY KEY AUTOINCREMENT, household TEXT NOT NULL, member TEXT NOT NULL, ts INTEGER NOT NULL,
    category TEXT NOT NULL, amount REAL NOT NULL, currency TEXT, source TEXT NOT NULL, ref TEXT,
    estimated INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS budget_spend_member ON budget_spend(member, ts);
CREATE INDEX IF NOT EXISTS budget_spend_household ON budget_spend(household, ts);
CREATE TABLE IF NOT EXISTS budget_merchant_cats (
    merchant_key TEXT PRIMARY KEY, category TEXT NOT NULL, source TEXT NOT NULL, ts INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS budget_insights (
    member TEXT NOT NULL, day TEXT NOT NULL, body TEXT NOT NULL, source TEXT NOT NULL, PRIMARY KEY (member, day));
"""

CATEGORIES = ("groceries", "dining", "shopping", "subscriptions", "gifts", "travel", "utilities", "health",
              "entertainment", "kids", "transport", "gift_cards", "crypto", "money_transfer", "other")
RISKY = ("gift_cards", "crypto", "money_transfer")
CATEGORY_TEXT = {"groceries": "groceries", "dining": "eating out", "shopping": "shopping", "subscriptions": "subscriptions",
                 "gifts": "gifts", "travel": "travel", "utilities": "bills", "health": "health", "entertainment": "fun and games",
                 "kids": "the kids", "transport": "getting around", "gift_cards": "gift cards", "crypto": "crypto",
                 "money_transfer": "money transfers", "other": "other things"}
MEMBER_TYPES = ("elder", "adult", "teen", "child", "caregiver", "guest")
DEFAULT_MEMBER_TYPE = "elder"           # unknown phone: the most careful thresholds
HOUSEHOLD = "household"                 # the `member` value that means "the whole household's envelope"
NOTIFY_AT, CONFIRM_OVER, FAMILY_OVER = 0.8, 1.0, 1.2
FAMILY_TYPES = ("elder", "teen", "child")
BUCKET_MIDPOINT = {"under_100": 50.0, "100_999": 550.0, "1000_4999": 3000.0, "5000_plus": 5000.0}
BUCKET_RANGE = {"under_100": (0, 100), "100_999": (100, 1000), "1000_4999": (1000, 5000), "5000_plus": (5000, 1e12)}
SAME_PURCHASE_S = 15 * 60
SUGGEST_DAYS = 90
ADVISOR_BUDGET_S = 6.0
GUESS_BUDGET_S = 4.0
DATA = Path(__file__).parent / "data" / "mcc_categories.json"

# ---------------------------------------------------------------- merchant hints (rules)
DOMAIN_HINTS: dict[str, str] = {
    # groceries
    "kroger": "groceries", "publix": "groceries", "safeway": "groceries", "albertsons": "groceries", "aldi": "groceries",
    "wholefoods": "groceries", "wholefoodsmarket": "groceries", "traderjoes": "groceries", "heb": "groceries",
    "instacart": "groceries", "costco": "groceries", "samsclub": "groceries", "foodlion": "groceries", "meijer": "groceries",
    "wegmans": "groceries", "giantfood": "groceries", "winndixie": "groceries", "sprouts": "groceries",
    # dining
    "doordash": "dining", "ubereats": "dining", "grubhub": "dining", "starbucks": "dining", "mcdonalds": "dining",
    "chickfila": "dining", "dominos": "dining", "pizzahut": "dining", "chipotle": "dining", "subway": "dining",
    "panerabread": "dining", "dunkindonuts": "dining", "wendys": "dining", "tacobell": "dining", "opentable": "dining",
    # shopping
    "amazon": "shopping", "walmart": "shopping", "target": "shopping", "ebay": "shopping", "etsy": "shopping",
    "bestbuy": "shopping", "homedepot": "shopping", "lowes": "shopping", "wayfair": "shopping", "macys": "shopping",
    "kohls": "shopping", "temu": "shopping", "shein": "shopping", "ikea": "shopping", "nordstrom": "shopping",
    # subscriptions
    "netflix": "subscriptions", "spotify": "subscriptions", "hulu": "subscriptions", "disneyplus": "subscriptions",
    "max": "subscriptions", "peacocktv": "subscriptions", "paramountplus": "subscriptions", "youtube": "subscriptions",
    "audible": "subscriptions", "siriusxm": "subscriptions", "patreon": "subscriptions",
    # travel / transport
    "airbnb": "travel", "expedia": "travel", "booking": "travel", "hotels": "travel", "delta": "travel",
    "united": "travel", "aa": "travel", "southwest": "travel", "marriott": "travel", "hilton": "travel",
    "uber": "transport", "lyft": "transport", "shell": "transport", "exxon": "transport", "chevron": "transport",
    "bp": "transport", "speedway": "transport", "wawa": "transport", "amtrak": "travel", "greyhound": "transport",
    # utilities / health
    "att": "utilities", "verizon": "utilities", "tmobile": "utilities", "xfinity": "utilities", "comcast": "utilities",
    "spectrum": "utilities", "duke-energy": "utilities", "dukeenergy": "utilities",
    "cvs": "health", "walgreens": "health", "riteaid": "health", "goodrx": "health",
    # entertainment / kids
    "steampowered": "entertainment", "steam": "entertainment", "playstation": "entertainment", "xbox": "entertainment",
    "nintendo": "entertainment", "roblox": "entertainment", "epicgames": "entertainment", "ticketmaster": "entertainment",
    "fandango": "entertainment", "stubhub": "entertainment", "toysrus": "kids", "carters": "kids",
    # gifts
    "1800flowers": "gifts", "ftd": "gifts", "proflowers": "gifts", "edibles": "gifts", "gofundme": "gifts",
    # the risky three
    "giftcards": "gift_cards", "giftcardmall": "gift_cards", "raise": "gift_cards", "cardcash": "gift_cards",
    "coinbase": "crypto", "binance": "crypto", "kraken": "crypto", "crypto": "crypto", "gemini": "crypto",
    "bitcoindepot": "crypto", "coinflip": "crypto", "coinhub": "crypto", "bitstop": "crypto", "athenabitcoin": "crypto",
    "westernunion": "money_transfer", "moneygram": "money_transfer", "remitly": "money_transfer", "wise": "money_transfer",
    "xoom": "money_transfer", "worldremit": "money_transfer", "zellepay": "money_transfer", "venmo": "money_transfer",
    "cash": "money_transfer", "cashapp": "money_transfer", "ria": "money_transfer", "ria-moneytransfer": "money_transfer",
}
NAME_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("gift_cards", re.compile(r"\b(e-?)?gift ?cards?\b|\bprepaid (visa|card)s?\b|\b(google play|itunes|apple|steam|vanilla) (gift )?cards?\b", re.I)),
    ("crypto", re.compile(r"\b(bitcoin|btc|crypto|ethereum|usdt|tether|coin ?atm|crypto ?atm)\b", re.I)),
    ("money_transfer", re.compile(r"\b(wire transfer|money transfer|money order|western union|moneygram|remittance|send money)\b", re.I)),
    ("groceries", re.compile(r"\b(grocery|groceries|supermarket|food market|farmers market)\b", re.I)),
    ("dining", re.compile(r"\b(restaurant|cafe|café|coffee|pizza|pizzeria|grill|diner|bistro|tavern|burger|sushi|taqueria|bakery|deli)\b", re.I)),
    ("health", re.compile(r"\b(pharmacy|drug ?store|clinic|dental|dentist|medical|hospital|optical|doctor)\b", re.I)),
    ("travel", re.compile(r"\b(airlines?|airways|hotel|motel|resort|inn|cruise)\b", re.I)),
    ("transport", re.compile(r"\b(gas station|fuel|petrol|parking|taxi|transit|toll)\b", re.I)),
    ("utilities", re.compile(r"\b(electric|power company|water (dept|department|utility)|utility|utilities|energy|internet service)\b", re.I)),
    ("kids", re.compile(r"\b(toys?|kids|children'?s|daycare|child care)\b", re.I)),
    ("gifts", re.compile(r"\b(florist|flowers|charity|donation)\b", re.I)),
    ("subscriptions", re.compile(r"\b(subscription|membership|monthly plan)\b", re.I)),
]

_mcc_cache: dict | None = None
_GUESSES: dict[str, str] = {}           # merchant key -> the advisor's category guess (mirrors budget_merchant_cats)
_mounted: dict[str, Any] = {}           # deps captured at mount (household lookups for check())


# ---------------------------------------------------------------- small helpers
def _q(store, sql: str, args: tuple = ()) -> list:
    """A read that tolerates another module's table not being there."""
    try:
        return store.q(sql, args)
    except sqlite3.OperationalError:
        return []


def ensure(store) -> None:
    store.ensure(SCHEMA)


def _ready(store) -> None:
    try:
        store.q("SELECT 1 FROM budget_envelopes LIMIT 1")
    except sqlite3.OperationalError:
        store.ensure(SCHEMA)


def money(amount) -> str:
    """$1,234.50 — the way every message writes an amount."""
    try:
        a = float(amount)
    except (TypeError, ValueError):
        a = 0.0
    return f"-${abs(a):,.2f}" if a < 0 else f"${a:,.2f}"


def category_text(category: str) -> str:
    return CATEGORY_TEXT.get(category, category.replace("_", " "))


# Exactly these characters count as white space for names and merchants (the browser extension mirrors the class).
WS_RE = re.compile("[ \t\n\r\f\v   -     　﻿]+")


def ws(value) -> str:
    """Every run of white space -> one space, then trimmed."""
    return WS_RE.sub(" ", "" if value is None else str(value)).strip(" ")


def merchant_key(merchant) -> str:
    """The canonical merchant identity: the web domain or else the name, white space collapsed (ws), lower-cased,
    one leading 'www.' removed. The same rule the cart hash uses."""
    if isinstance(merchant, dict):
        raw = ws(merchant.get("domain")) or ws(merchant.get("name"))
    else:
        raw = ws(merchant)
    raw = raw.lower()
    return raw[4:] if raw.startswith("www.") else raw


def _alnum(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


# ---------------------------------------------------------------- member type
def member_type(store, member: str | None, deps: dict | None = None) -> str:
    """elder | adult | teen | child | caregiver | guest for a device id.
    The assurance member profile wins; then a kids profile (child); then the circle role (caregiver, a verifier is an
    adult, the owner an elder); an unknown phone gets the elder thresholds, the most careful ones."""
    if not member:
        return DEFAULT_MEMBER_TYPE
    r = _q(store, "SELECT type FROM member_profiles WHERE device=?", (member,))
    if r and r[0]["type"] in MEMBER_TYPES:
        return r[0]["type"]
    if member.startswith("lan:"):
        return "guest"
    if _q(store, "SELECT 1 FROM kid_profiles WHERE device=?", (member,)):
        return "child"
    deps = deps if deps is not None else _mounted.get("deps")
    fn = (deps or {}).get("roles_of")
    if fn:
        try:
            role = (fn(household_for(deps, member)) or {}).get(member)
        except Exception:  # noqa: BLE001
            role = None
        if role == "caregiver":
            return "caregiver"
        if role == "verifier":
            return "adult"
        if role == "owner":
            return "elder"
    return DEFAULT_MEMBER_TYPE


def _household(store, member: str, deps: dict | None = None) -> str:
    deps = deps if deps is not None else _mounted.get("deps")
    if deps and deps.get("household_of"):
        return household_for(deps, member)
    r = _q(store, "SELECT household FROM member_profiles WHERE device=?", (member,))
    if r and r[0]["household"]:
        return r[0]["household"]
    r = _q(store, "SELECT household FROM purchase_requests WHERE member=? ORDER BY created DESC LIMIT 1", (member,))
    return r[0]["household"] if r else "home"


# ---------------------------------------------------------------- categories
def load_mcc(path: str | Path | None = None) -> dict:
    global _mcc_cache
    if path is None and _mcc_cache is not None:
        return _mcc_cache
    try:
        data = json.loads(Path(path or DATA).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.exception("mcc table unreadable")
        data = {"codes": {}, "ranges": []}
    if path is None:
        _mcc_cache = data
    return data


def mcc_lookup(mcc) -> dict | None:
    """{mcc, category, label} for a 4-digit merchant category code, or None."""
    if mcc is None or str(mcc).strip() == "":
        return None
    try:
        code = int(str(mcc).strip())
    except ValueError:
        return None
    key = f"{code:04d}"
    t = load_mcc()
    hit = t.get("codes", {}).get(key)
    if hit:
        return {"mcc": key, "category": hit["category"], "label": hit["label"]}
    for rg in t.get("ranges", []):
        if rg["from"] <= code <= rg["to"]:
            return {"mcc": key, "category": rg["category"], "label": rg["label"]}
    return None


def _hint(merchant: dict) -> str | None:
    domain = merchant_key({"domain": merchant.get("domain")}) if merchant.get("domain") else ""
    if domain:
        labels = [p for p in domain.split(".") if p]
        core = labels[:-1] if len(labels) > 1 else labels
        for part in reversed(core):                       # shop.kroger.com -> kroger before shop
            for cand in (part, part.replace("-", "")):
                if cand in DOMAIN_HINTS:
                    return DOMAIN_HINTS[cand]
    name = str(merchant.get("name") or "")
    squashed = _alnum(name)
    if squashed in DOMAIN_HINTS:
        return DOMAIN_HINTS[squashed]
    for word in re.findall(r"[a-z0-9']+", name.lower()):
        w = word.replace("'", "")                          # a single word of a name only hints the ordinary
        if len(w) >= 5 and DOMAIN_HINTS.get(w) not in (None, *RISKY):   # categories ("Cash & Carry" is not a transfer)
            return DOMAIN_HINTS[w]
    for cat, rx in NAME_PATTERNS:
        if rx.search(name) or (domain and rx.search(domain.replace("-", " ").replace(".", " "))):
            return cat
    return None


def _risky_in(merchant: dict, items: list) -> str | None:
    for it in items or []:
        if not isinstance(it, dict):
            continue
        c = str(it.get("category") or "").strip().lower()
        if c in RISKY:
            return c
        name = str(it.get("name") or "")
        for cat, rx in NAME_PATTERNS[:3]:
            if rx.search(name):
                return cat
    m = mcc_lookup(merchant.get("mcc"))
    if m and m["category"] in RISKY:
        return m["category"]
    name = " ".join(str(merchant.get(k) or "") for k in ("name", "domain"))
    for cat, rx in NAME_PATTERNS[:3]:
        if rx.search(name.replace(".", " ")):
            return cat
    h = _hint(merchant)
    return h if h in RISKY else None


def categorize(merchant: dict, items: list) -> str:
    """The purchase's category, rules only (see the module docstring for the order)."""
    merchant = merchant if isinstance(merchant, dict) else {"name": str(merchant or "")}
    risky = _risky_in(merchant, items)
    if risky:
        return risky
    m = mcc_lookup(merchant.get("mcc"))
    if m and m["category"] != "other":
        return m["category"]
    h = _hint(merchant)
    if h:
        return h
    counts: dict[str, int] = {}
    for it in items or []:
        c = str((it or {}).get("category") or "").strip().lower() if isinstance(it, dict) else ""
        if c in CATEGORIES and c != "other":
            counts[c] = counts.get(c, 0) + 1
    if counts:
        return max(sorted(counts), key=lambda c: counts[c])
    g = _GUESSES.get(merchant_key(merchant))
    if g in CATEGORIES:
        return g
    return m["category"] if m else "other"


def _load_guesses(store) -> None:
    for r in _q(store, "SELECT merchant_key, category FROM budget_merchant_cats"):
        _GUESSES[r["merchant_key"]] = r["category"]


async def guess_category(store, deps: dict, merchant: dict, items: list) -> str | None:
    """Ask the advisor once per merchant (4 s budget) and cache the answer; only used when the rules say 'other'.
    A guess never makes a purchase look safer: risky categories always come from the rules."""
    key = merchant_key(merchant)
    if not key:
        return None
    if key in _GUESSES:
        return _GUESSES[key]
    fn = (deps or {}).get("advisor_categorize") or _advisor_fn("categorize")
    if not fn:
        return None
    try:
        if (deps or {}).get("advisor_categorize"):
            cat = await asyncio.wait_for(call(fn, merchant, items), GUESS_BUDGET_S)
        else:
            cat = await asyncio.wait_for(call(fn, store, deps, merchant, items), GUESS_BUDGET_S)
    except Exception:  # noqa: BLE001 - a guess is an extra
        return None
    cat = str(cat or "").strip().lower()
    if cat not in CATEGORIES:
        return None
    _ready(store)
    store.x("INSERT OR REPLACE INTO budget_merchant_cats(merchant_key,category,source,ts) VALUES(?,?,?,?)",
            (key, cat, "advisor", int(time.time())))
    _GUESSES[key] = cat
    return cat


def _advisor_fn(name: str):
    try:
        mod = importlib.import_module(".advisor", __package__)
    except ImportError:
        return None
    fn = getattr(mod, name, None) if name != "categorize" else getattr(mod, "categorize_merchant", None) or getattr(mod, "categorize", None)
    return fn if callable(fn) else None


# ---------------------------------------------------------------- months + spend
def month_bounds(now: float | None = None, offset: int = 0) -> dict:
    """Local calendar month `offset` months from now: {start, end, label, day, days}."""
    d = dt.datetime.fromtimestamp(now if now is not None else time.time())
    y, m = d.year, d.month + offset
    while m < 1:
        y, m = y - 1, m + 12
    while m > 12:
        y, m = y + 1, m - 12
    start = dt.datetime(y, m, 1)
    ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
    end = dt.datetime(ny, nm, 1)
    days = calendar.monthrange(y, m)[1]
    day = d.day if offset == 0 else days
    return {"start": int(start.timestamp()), "end": int(end.timestamp()), "label": f"{y:04d}-{m:02d}",
            "name": start.strftime("%B"), "day": day, "days": days}


def record_spend(store, member: str, category: str, amount: float, source: str = "card", ref: str | None = None,
                 household: str | None = None, currency: str = "USD", ts: int | None = None, estimated: bool = False) -> int:
    """Count spend that did not come through an approved purchase request (a card authorization matched outside
    purchases.evaluate, a manual entry...). Returns the row id."""
    _ready(store)
    category = category if category in CATEGORIES else "other"
    return store.x("INSERT INTO budget_spend(household,member,ts,category,amount,currency,source,ref,estimated) "
                   "VALUES(?,?,?,?,?,?,?,?,?)",
                   (household or _household(store, member), member, int(ts or time.time()), category, float(amount),
                    (currency or "USD").upper()[:3], str(source)[:20], (str(ref)[:80] if ref else None), int(estimated)))


_MW_APP_NAMES: dict[str, str] | None = None


def _mw_category(kind: str, app: str | None) -> str:
    if kind == "gift_card":
        return "gift_cards"
    if kind in ("transfer", "new_recipient"):
        return "money_transfer"
    global _MW_APP_NAMES
    if _MW_APP_NAMES is None:
        try:
            from . import moneywatch
            _MW_APP_NAMES = {k: v["name"] for k, v in moneywatch.TEMPLATES.items()}
        except Exception:  # noqa: BLE001
            _MW_APP_NAMES = {}
    name = _MW_APP_NAMES.get(app or "")
    if name:
        c = categorize({"name": name}, [])
        if c not in RISKY:
            return c
    return "other"


def spend_by_category(store, start: int, end: int, member: str | None = None, household: str | None = None) -> dict:
    """{category: {"spent": float, "estimated": bool}} for one member (or a whole household) between start and end."""
    _ready(store)
    out: dict[str, dict] = {}

    def add(cat, amt, est=False):
        cat = cat if cat in CATEGORIES else "other"
        e = out.setdefault(cat, {"spent": 0.0, "estimated": False})
        e["spent"] += float(amt or 0)
        e["estimated"] = e["estimated"] or bool(est)

    who, arg = ("member=?", member) if member else ("household=?", household or "home")
    approved = _q(store, f"SELECT created, amount, category FROM purchase_requests WHERE {who} AND decision='approved' "
                         "AND synthetic=0 AND created>=? AND created<?", (arg, start, end))
    for r in approved:
        add(r["category"], r["amount"])
    for r in _q(store, f"SELECT category, SUM(amount) a, MAX(estimated) e FROM budget_spend WHERE {who} AND ts>=? AND ts<? "
                       "GROUP BY category", (arg, start, end)):
        add(r["category"], r["a"], r["e"])
    mw_who = ("device=?", member) if member else ("household=?", household or "home")
    events = _q(store, f"SELECT ts, kind, app, amount_bucket, direction FROM money_events WHERE {mw_who[0]} AND ts>=? AND ts<? "
                       "AND ((kind IN ('purchase','gift_card') AND COALESCE(direction,'out')!='in') "
                       "OR (kind IN ('transfer','new_recipient') AND direction='out'))", (mw_who[1], start, end))
    for ev in events:
        bucket = ev["amount_bucket"]
        if bucket not in BUCKET_MIDPOINT:
            continue
        lo, hi = BUCKET_RANGE[bucket]
        if any(abs(a["created"] - ev["ts"]) <= SAME_PURCHASE_S and lo <= float(a["amount"]) < hi for a in approved):
            continue                                       # the same purchase Guardian already approved
        add(_mw_category(ev["kind"], ev["app"]), BUCKET_MIDPOINT[bucket], True)
    for e in out.values():
        e["spent"] = round(e["spent"], 2)
    return out


def _scope_of(member: str | None, household: str) -> str:
    return f"{HOUSEHOLD}:{household}" if member in (None, HOUSEHOLD) else member


def envelopes_of(store, scope: str) -> dict:
    return {r["category"]: {"limit": float(r["limit_amt"]), "rollover": bool(r["rollover"])}
            for r in _q(store, "SELECT category, limit_amt, rollover FROM budget_envelopes WHERE scope=?", (scope,))}


def _effective_limit(store, env: dict, category: str, member: str | None, household: str, now: float | None) -> tuple[float, float]:
    """(limit this month, rollover amount added)."""
    limit = float(env["limit"])
    if not env.get("rollover"):
        return limit, 0.0
    prev = month_bounds(now, -1)
    spent_prev = spend_by_category(store, prev["start"], prev["end"], member=member, household=household).get(category, {}).get("spent", 0.0)
    extra = round(max(0.0, limit - spent_prev), 2)
    return limit + extra, extra


def check(store, member: str, category: str, amount: float, now: float | None = None) -> dict:
    """The budget side of a purchase decision.
    -> {envelope, spent, limit, after, level_hint, scope, estimated}. envelope is the category name when an envelope
    exists (the member's own first, then the household's), else None; level_hint is auto|notify|confirm|family."""
    _ready(store)
    category = category if category in CATEGORIES else "other"
    amount = float(amount or 0)
    household = _household(store, member)
    month = month_bounds(now)
    env, scope, spend_member = None, None, member
    mine = envelopes_of(store, member).get(category)
    if mine:
        env, scope = mine, "member"
    else:
        hh = envelopes_of(store, _scope_of(None, household)).get(category)
        if hh:
            env, scope, spend_member = hh, "household", None
    spent_map = spend_by_category(store, month["start"], month["end"], member=spend_member, household=household)
    s = spent_map.get(category, {"spent": 0.0, "estimated": False})
    spent = round(s["spent"], 2)
    after = round(spent + amount, 2)
    if not env:
        return {"envelope": None, "spent": spent, "limit": None, "after": after, "level_hint": "auto", "scope": None,
                "estimated": s["estimated"], "month": month["label"]}
    limit, _extra = _effective_limit(store, env, category, spend_member, household, now)
    ratio = (after / limit) if limit > 0 else (math.inf if after > 0 else 0.0)
    if ratio > FAMILY_OVER and member_type(store, member) in FAMILY_TYPES:
        hint = "family"
    elif ratio > CONFIRM_OVER:
        hint = "confirm"
    elif ratio >= NOTIFY_AT:
        hint = "notify"
    else:
        hint = "auto"
    return {"envelope": category, "spent": spent, "limit": round(limit, 2), "after": after, "level_hint": hint,
            "scope": scope, "estimated": s["estimated"], "month": month["label"]}


def overview(store, member: str | None, household: str, now: float | None = None) -> dict:
    """GET /api/f/budget body for one member (or the household when member is None/'household')."""
    _ready(store)
    month = month_bounds(now)
    scope = _scope_of(member, household)
    is_hh = member in (None, HOUSEHOLD)
    spend_member = None if is_hh else member
    spent_map = spend_by_category(store, month["start"], month["end"], member=spend_member, household=household)
    envs = envelopes_of(store, scope)
    hh_envs = {} if is_hh else envelopes_of(store, _scope_of(None, household))
    hh_spent = None
    rows = []
    for cat in CATEGORIES:
        env, env_scope, sm, smap = envs.get(cat), ("household" if is_hh else "member"), spend_member, spent_map
        if not env and cat in hh_envs:
            if hh_spent is None:
                hh_spent = spend_by_category(store, month["start"], month["end"], member=None, household=household)
            env, env_scope, sm, smap = hh_envs[cat], "household", None, hh_spent
        if not env:
            continue
        s = smap.get(cat) or {"spent": 0.0, "estimated": False}
        limit, extra = _effective_limit(store, env, cat, sm, household, now)
        spent = round(s["spent"], 2)
        projected = round(spent / max(1, month["day"]) * month["days"], 2)
        rows.append({"category": cat, "label": category_text(cat), "limit": round(limit, 2), "base_limit": env["limit"],
                     "spent": spent, "remaining": round(limit - spent, 2), "projected": projected,
                     "rollover": env["rollover"], "rollover_amount": extra, "estimated": s["estimated"], "scope": env_scope})
    budgeted = {r["category"] for r in rows}
    unbudgeted = [{"category": c, "label": category_text(c), "spent": v["spent"], "estimated": v["estimated"]}
                  for c, v in sorted(spent_map.items()) if c not in budgeted and v["spent"]]
    tl = round(sum(r["limit"] for r in rows), 2)
    ts = round(sum(r["spent"] for r in rows), 2)
    return {"month": month["label"], "month_name": month["name"], "member": HOUSEHOLD if is_hh else member,
            "scope": "household" if is_hh else "member", "envelopes": rows,
            "total": {"limit": tl, "spent": ts, "remaining": round(tl - ts, 2),
                      "projected": round(sum(r["projected"] for r in rows), 2),
                      "spent_all": round(sum(v["spent"] for v in spent_map.values()), 2)},
            "unbudgeted": unbudgeted, "categories": list(CATEGORIES)}


def set_envelope(store, member: str | None, household: str, category: str, limit, rollover: bool | None,
                 by: str | None = None) -> dict:
    _ready(store)
    category = str(category or "").strip().lower()
    if category not in CATEGORIES:
        raise HTTPException(400, "Pick one of the budget categories: " + ", ".join(CATEGORIES))
    scope = _scope_of(member, household)
    if limit in (None, "", 0, "0"):
        store.x("DELETE FROM budget_envelopes WHERE scope=? AND category=?", (scope, category))
        return {"ok": True, "removed": True, "category": category, "member": member or HOUSEHOLD}
    try:
        lim = round(float(limit), 2)
    except (TypeError, ValueError):
        raise HTTPException(400, "The limit should be an amount of money, like 300") from None
    if not (0 < lim <= 1_000_000):
        raise HTTPException(400, "The limit should be more than $0 and less than $1,000,000")
    cur = envelopes_of(store, scope).get(category)
    roll = bool(rollover) if rollover is not None else bool(cur and cur["rollover"])
    store.x("""INSERT INTO budget_envelopes(scope,household,category,limit_amt,rollover,updated,updated_by) VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(scope,category) DO UPDATE SET limit_amt=excluded.limit_amt, rollover=excluded.rollover,
               updated=excluded.updated, updated_by=excluded.updated_by""",
            (scope, household, category, lim, int(roll), int(time.time()), by))
    return {"ok": True, "category": category, "limit": lim, "rollover": roll, "member": member or HOUSEHOLD}


# ---------------------------------------------------------------- insights + suggestions
def _facts(store, member: str | None, household: str, now: float | None = None) -> dict:
    ov = overview(store, member, household, now)
    return {"month": ov["month"], "envelopes": ov["envelopes"], "unbudgeted": ov["unbudgeted"], "total": ov["total"]}


def rule_insights(facts: dict) -> list[str]:
    out: list[str] = []
    for e in facts["envelopes"]:
        name = e["label"].capitalize()
        if e["spent"] > e["limit"]:
            out.append(f"{name} is over its {money(e['limit'])} limit this month ({money(e['spent'])} so far).")
        elif e["projected"] > e["limit"] and e["spent"] > 0:
            out.append(f"At this pace, {e['label']} will reach about {money(e['projected'])} by the end of the month. "
                       f"The limit is {money(e['limit'])}.")
        elif e["limit"] and e["spent"] >= NOTIFY_AT * e["limit"]:
            out.append(f"{name} has {money(e['remaining'])} left this month.")
    spent = facts["envelopes"] + facts["unbudgeted"]
    if spent:
        top = max(spent, key=lambda e: e["spent"])
        if top["spent"] > 0:
            out.append(f"Your biggest spending this month is {top['label']}: {money(top['spent'])}.")
    risky = [u for u in facts["unbudgeted"] if u["category"] in RISKY and u["spent"] > 0]
    for u in risky:
        out.append(f"There was {money(u['spent'])} in {u['label']} this month. If anyone asked you to pay that way, "
                   f"please talk to a family member.")
    if not facts["envelopes"]:
        out.append("You haven't set a budget yet. Tap 'Suggest my budget' and Guardian will propose one from your spending.")
    if not out:
        out.append("Everything is inside your budget this month. Nice work.")
    return out[:6]


def _resolve_advisor(deps: dict, name: str):
    fn = (deps or {}).get(f"advisor_{name}")
    if fn:
        return fn, False
    fn = _advisor_fn(name)
    return (fn, True) if fn else (None, False)


async def insights(store, deps: dict, member: str | None, household: str, now: float | None = None,
                   force: bool = False) -> dict:
    _ready(store)
    key = member or HOUSEHOLD
    day = dt.date.fromtimestamp(now if now is not None else time.time()).isoformat()
    if not force:
        r = _q(store, "SELECT body, source FROM budget_insights WHERE member=? AND day=?", (key, day))
        if r:
            return {"member": key, "day": day, "insights": json.loads(r[0]["body"]), "source": r[0]["source"], "cached": True}
    facts = _facts(store, member, household, now)
    lines, source = None, "rules"
    fn, mod_style = _resolve_advisor(deps, "budget_insights")
    if fn:
        try:
            res = await asyncio.wait_for(call(fn, store, deps, key, facts) if mod_style else call(fn, key, facts), ADVISOR_BUDGET_S)
            if isinstance(res, dict):
                res = res.get("insights")
            if isinstance(res, list):
                lines = [str(x).strip()[:300] for x in res if str(x).strip()][:6] or None
                source = "advisor" if lines else "rules"
        except Exception:  # noqa: BLE001 - the advisor is an extra
            log.info("advisor budget insights unavailable", exc_info=True)
    if not lines:
        lines, source = rule_insights(facts), "rules"
    store.x("INSERT OR REPLACE INTO budget_insights(member,day,body,source) VALUES(?,?,?,?)", (key, day, json.dumps(lines), source))
    store.x("DELETE FROM budget_insights WHERE day<?", ((dt.date.fromisoformat(day) - dt.timedelta(days=7)).isoformat(),))
    return {"member": key, "day": day, "insights": lines, "source": source, "cached": False}


def history(store, member: str | None, household: str, days: int = SUGGEST_DAYS, now: float | None = None) -> dict:
    end = int(now if now is not None else time.time())
    start = end - days * 86400
    spend = spend_by_category(store, start, end + 1, member=None if member in (None, HOUSEHOLD) else member, household=household)
    months = days / 30.0
    return {"days": days, "by_category": {c: {"total": v["spent"], "monthly": round(v["spent"] / months, 2),
                                               "estimated": v["estimated"]} for c, v in spend.items()}}


def rule_suggestions(hist: dict) -> list[dict]:
    out = []
    for cat in CATEGORIES:
        h = hist["by_category"].get(cat)
        if not h or h["monthly"] <= 0 or cat in RISKY:
            continue
        lim = max(10.0, math.ceil(h["monthly"] * 1.1 / 10.0) * 10.0)
        out.append({"category": cat, "label": category_text(cat), "limit": lim, "average": h["monthly"],
                    "why": f"You spent about {money(h['monthly'])} a month on {category_text(cat)} lately. "
                           f"This leaves a little room."})
    return out


async def suggest(store, deps: dict, member: str | None, household: str, now: float | None = None) -> dict:
    hist = history(store, member, household, now=now)
    sugg, source = None, "rules"
    fn, mod_style = _resolve_advisor(deps, "budget_suggest")
    if fn:
        try:
            key = member or HOUSEHOLD
            res = await asyncio.wait_for(call(fn, store, deps, key, hist) if mod_style else call(fn, key, hist), ADVISOR_BUDGET_S)
            if isinstance(res, dict):
                res = res.get("suggestions")
            clean = []
            for s in res or []:
                cat = str((s or {}).get("category", "")).strip().lower()
                try:
                    lim = round(float(s.get("limit")), 2)
                except (TypeError, ValueError, AttributeError):
                    continue
                if cat in CATEGORIES and 0 < lim <= 1_000_000:
                    avg = (hist["by_category"].get(cat) or {}).get("monthly", 0.0)
                    clean.append({"category": cat, "label": category_text(cat), "limit": lim, "average": avg,
                                  "why": str(s.get("why") or "").strip()[:300] or "Suggested from your recent spending."})
            if clean:
                sugg, source = clean, "advisor"
        except Exception:  # noqa: BLE001
            log.info("advisor budget suggestions unavailable", exc_info=True)
    if sugg is None:
        sugg = rule_suggestions(hist)
    return {"member": member or HOUSEHOLD, "suggestions": sugg, "source": source, "days": hist["days"],
            "note": "Nothing changes until you accept a row." if sugg else
                    "There isn't enough spending yet to suggest a budget. Try again in a few weeks."}


# ---------------------------------------------------------------- who may see / change a member's money
def _role(deps: dict, device: str | None, household: str) -> str:
    if device is None:
        return "admin"
    fn = (deps or {}).get("roles_of")
    if not fn:
        return "owner"
    try:
        return str((fn(household) or {}).get(device, "owner"))
    except Exception:  # noqa: BLE001
        return "owner"


def may_view(deps: dict, caller: str | None, member: str | None) -> bool:
    """The member, the family's verifiers and caregivers (read-only), and the admin may see a member's money.
    The household's own envelopes are visible to everyone in the household."""
    if caller is None or member in (None, HOUSEHOLD) or caller == member:
        return True
    hh = household_for(deps, caller)
    if household_for(deps, member) != hh:
        return False
    return _role(deps, caller, hh) in ("verifier", "caregiver")


def may_manage(deps: dict, caller: str | None, member: str | None) -> bool:
    """The member themselves, a verifier in the same household, or the admin. The household's envelopes: anyone in
    the household who is not a caregiver (caregivers are refused before this by people.caregiver_guard)."""
    if caller is None or caller == member:
        return True
    hh = household_for(deps, caller)
    if member in (None, HOUSEHOLD):
        return _role(deps, caller, hh) != "caregiver"
    if household_for(deps, member) != hh:
        return False
    return _role(deps, caller, hh) == "verifier"


NOT_YOURS = "Only the person, the family's verifiers and the Security Center admin can see or change this."


def _hh(deps: dict, me: str | None, member: str | None) -> str:
    """The household a budget request is about: the caller's (a device), else the member's (the admin)."""
    if me:
        return household_for(deps, me)
    return household_for(deps, member) if member not in (None, HOUSEHOLD) else "home"


def _member_arg(caller: str | None, member: str | None) -> str | None:
    m = (member or "").strip() or None
    if m is None:
        return caller if caller else HOUSEHOLD
    return m[:120]


# ---------------------------------------------------------------- family dashboard
def summary(store, household: str) -> dict:
    try:
        ov = overview(store, None, household)
        n = store.q("SELECT COUNT(*) n FROM budget_envelopes WHERE household=?", (household,))[0]["n"]
    except sqlite3.OperationalError:
        return {"envelopes": 0, "month": month_bounds()["label"], "spent_month": 0.0}
    return {"envelopes": int(n), "month": ov["month"], "spent_month": ov["total"]["spent_all"],
            "household_envelopes": len(ov["envelopes"])}


# ---------------------------------------------------------------- routes
def mount(r, deps: dict):
    store, device_auth, require_auth = deps["store"], deps["device_auth"], deps["require_auth"]
    store.ensure(SCHEMA)
    _mounted["deps"] = deps
    _load_guesses(store)
    either = device_or_admin(device_auth, require_auth)
    from .people import caregiver_guard            # a caregiver can see the budget but never change it

    @r.get("/api/f/budget")
    async def budget_get(member: str | None = None, me: str | None = Depends(either)):
        m = _member_arg(me, member)
        if not may_view(deps, me, m):
            raise HTTPException(403, NOT_YOURS)
        household = _hh(deps, me, m)
        return overview(store, None if m == HOUSEHOLD else m, household)

    @r.post("/api/f/budget")
    async def budget_set(body: dict = Body(...), me: str | None = Depends(either),
                         _cg=Depends(caregiver_guard(deps, "set_budget"))):
        m = _member_arg(me, str(body["member"]) if body.get("member") else None)
        if not may_manage(deps, me, m):
            raise HTTPException(403, NOT_YOURS)
        household = _hh(deps, me, m)
        out = set_envelope(store, None if m == HOUSEHOLD else m, household, body.get("category"), body.get("limit"),
                           body.get("rollover"), by=me or "admin")
        store.x("DELETE FROM budget_insights WHERE member=?", (m,))          # insights follow the new limits
        return out

    @r.get("/api/f/budget/insights")
    async def budget_insights(member: str | None = None, me: str | None = Depends(either)):
        m = _member_arg(me, member)
        if not may_view(deps, me, m):
            raise HTTPException(403, NOT_YOURS)
        household = _hh(deps, me, m)
        return await insights(store, deps, None if m == HOUSEHOLD else m, household)

    @r.post("/api/f/budget/suggest")
    async def budget_suggest(body: dict = Body(default={}), me: str | None = Depends(either)):
        m = _member_arg(me, str(body["member"]) if (body or {}).get("member") else None)
        if not may_view(deps, me, m):
            raise HTTPException(403, NOT_YOURS)
        household = _hh(deps, me, m)
        return await suggest(store, deps, None if m == HOUSEHOLD else m, household)

    return {"routes": ["/api/f/budget", "/api/f/budget/insights", "/api/f/budget/suggest"]}
