"""My exposure (Part 7) — a self-check of where a family member's OWN information is exposed, and how to fix it.

This is a self-check, never a people-search tool:

  * Only your own identifiers. A member adds them from their own linked phone (device auth = that member). A verifier
    may look at another member's results, or start a check for them, only when that member switched on "Let my circle
    check my exposure" from their own phone. Nobody (the admin included) can add identifiers for someone else, and
    there is no "search a person" anywhere.
  * Emails are verified before any automated profile lookup: automatically when the phone's connected mailbox is that
    address (mailbox.py, read-only), otherwise with a 6-digit code that Guardian emails ONLY when SMTP_URL and
    SMTP_FROM are set. Without SMTP the email is "self-declared": breach and paste lookups only (Have I Been Pwned's
    own model), never Gravatar or any other discovery on it.
  * Name, town, phone and date of birth are never sent to anyone by Guardian. People-search sites and Google get
    pre-filled links that the person opens themselves; the links are built in the reply and never stored or fetched
    by the server. No scraping of people-search sites. Guardian tracks only what the person marks.
  * Identifiers are encrypted at rest (Fernet; <DATA_DIR>/exposure_ids.key, 0600, like the mailbox token key) with a
    keyed hash for de-duplication. Findings keep the site name, category, date, URL and the person's status — never a
    breached password or what a leak contained.
  * One full check per identifier per 24 h. Username discovery (the WhatsMyName dataset, CC BY-SA 4.0, bundled in
    data/) runs in the background at <= 4 requests/s, 6 s per site, with the honest User-Agent below. Each site is
    labelled possible_match / not_found / unable_to_check / failed: a blocked or rate-limited answer is never "not
    found". Sites that list anti-automation protection are not requested at all (unable_to_check; open them yourself).
    Every request passes an SSRF guard (private, loopback, link-local, CGNAT and metadata addresses refused after DNS
    resolution and on every redirect hop); profile pictures and other media are never loaded.

Routes (bearer device token unless noted). ?member= / {member}: another member's circle id, only through covered.py
(Part 8B: that member's consent for this caller, presence "covered_lookup", proven identifiers only, the member told):
    GET    /api/f/exposure[?member=]                 score, summary, masked identifiers, findings, next_steps, last_scan
    POST   /api/f/exposure/identifiers               {kind: email|phone|username|name|city_state, value, label?}
    POST   /api/f/exposure/identifiers/{id}/verify   {code} | {resend: true} | {} (= ask the connected mailbox again)
    DELETE /api/f/exposure/identifiers/{id}          also deletes that identifier's findings
    POST   /api/f/exposure/scan                      {member?, identifier_id?} -> 202 {scan_id, status, identifiers, skipped}
    GET    /api/f/exposure/scan/{id}
    POST   /api/f/exposure/findings/{id}             {status: open|fixing|fixed|ignored (aliases done, not_me)}
    GET    /api/f/exposure/brokers[?member=]         people-search checklist with pre-filled links (built here, no-store)
    POST   /api/f/exposure/brokers/{id}              {status: found|requested|gone|not_listed|check_again}
    GET    /api/f/exposure/consent    POST {circle_ok}   legacy switch: on = every verifier (covered.py), off = nobody
    GET    /api/f/exposure/playbooks                 account / phone / google / credit / gov / search steps
    GET    /api/f/exposure/catalog                   device or admin
    POST   /api/admin/exposure/catalog               admin: add or replace an extra entry (validated)
    POST   /api/admin/exposure/catalog/{id}/hide     admin: {hidden: true|false}; built-in entries are hidden, never deleted

Part 7B "Opt me out" — removal requests for the member's OWN data (own phone only; no verifier access):
    GET    /api/f/exposure/optout/profile            {profile: {full_name, state, state_name, city, email_for_replies} masked, set, ...}
    POST   /api/f/exposure/optout/profile            any subset of {full_name, state, city, email_for_replies}; blank = keep
    DELETE /api/f/exposure/optout/profile
    POST   /api/f/exposure/optout/plan               {brokers?: [ids]} -> {state, brokers: [...], nationwide: [...], confirmations: [...]}
    POST   /api/f/exposure/optout/{broker}/status    {status: sent|awaiting_confirmation|confirmed|gone|refused|no_reply}
    GET    /api/f/exposure/optout/followup/{broker}  the follow-up letter (409 when nothing was sent)
    POST   /api/f/exposure/brokers/{id} also takes {listing_url} (the member's own listing, encrypted) for the letter.
  Guardian never sends email for the member and never fills in or submits a form: each letter is a mailto: link the
  member sends from their own mail app (split into numbered drafts when long), built in the reply and never stored.
  The legal basis comes from data/state_privacy_laws.json (each row checked against the state's statute or attorney
  general page); a law is named only for a state that has one, otherwise the request is a polite voluntary one.
  Opt-out name / state / town / email are encrypted like identifiers. The mailbox worker (when connected for the reply
  address) hands this module broker mail in memory; only "broker id + time" of a confirmation request is kept.

Optional deps: exposure_env (dict, default os.environ), exposure_transport (httpx transport for Gravatar and the
username check), exposure_resolver (host -> [ip]), exposure_smtp_send(to, subject, body), exposure_inline (run scans
before answering; tests), exposure_rate (requests per second), exposure_hibp_gap_s, mailbox (set by mailbox.py),
breach (BreachWatch), settings (data_dir), roles_of (circle roles, via people.py).
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import smtplib
import socket
import ssl
import time
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlparse

import httpx
from fastapi import Body, Depends, Header, HTTPException
from fastapi.responses import JSONResponse

from .common import call, device_or_admin, household_for

log = logging.getLogger("guardian.features.exposure")

SCHEMA = """
CREATE TABLE IF NOT EXISTS exposure_identifiers (
    id INTEGER PRIMARY KEY AUTOINCREMENT, member TEXT NOT NULL, kind TEXT NOT NULL, value_enc BLOB NOT NULL,
    value_hash TEXT NOT NULL, label TEXT, verified INTEGER NOT NULL DEFAULT 0, verified_how TEXT, added INTEGER NOT NULL,
    UNIQUE (member, value_hash));
CREATE TABLE IF NOT EXISTS exposure_findings (
    id INTEGER PRIMARY KEY AUTOINCREMENT, member TEXT NOT NULL, identifier_id INTEGER NOT NULL DEFAULT 0,
    source_id TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, url TEXT, found_ts INTEGER NOT NULL,
    severity TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open', status_ts INTEGER, details_json TEXT,
    UNIQUE (member, identifier_id, source_id, kind, title));
CREATE TABLE IF NOT EXISTS exposure_scans (
    id INTEGER PRIMARY KEY AUTOINCREMENT, member TEXT NOT NULL, ts INTEGER NOT NULL, kind TEXT NOT NULL, result_json TEXT);
CREATE TABLE IF NOT EXISTS exposure_consent (
    member TEXT PRIMARY KEY, circle_ok INTEGER NOT NULL DEFAULT 0, ts INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS exposure_catalog_extra (
    id TEXT PRIMARY KEY, json TEXT, hidden INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS exposure_codes (
    identifier_id INTEGER PRIMARY KEY, code_hash TEXT NOT NULL, expires INTEGER NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0, sent_ts INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS exposure_last (
    identifier_id INTEGER PRIMARY KEY, member TEXT NOT NULL, last_full INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS exposure_optout_profile (
    member TEXT PRIMARY KEY, name_enc BLOB, state_enc BLOB, city_enc BLOB, email_enc BLOB, updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS exposure_optout (
    member TEXT NOT NULL, broker TEXT NOT NULL, status TEXT NOT NULL, status_ts INTEGER NOT NULL, sent_ts INTEGER,
    due INTEGER, sends INTEGER NOT NULL DEFAULT 0, told INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (member, broker));
CREATE TABLE IF NOT EXISTS exposure_optout_confirm (
    member TEXT NOT NULL, broker TEXT NOT NULL, ts INTEGER NOT NULL, PRIMARY KEY (member, broker));
CREATE TABLE IF NOT EXISTS exposure_listings (
    member TEXT NOT NULL, broker TEXT NOT NULL, urls_enc BLOB NOT NULL, PRIMARY KEY (member, broker));
"""

DAY = 86400
KEY_FILE = "exposure_ids.key"
DATA = Path(__file__).parent / "data"
CATALOG_FILE = DATA / "exposure_catalog.json"
WMN_FILE = DATA / "wmn-data.json"
USER_AGENT = "GuardianExposureCheck/1.0 (personal self-check)"
REQ_PER_S = 4.0
SITE_TIMEOUT_S = 6.0
SCAN_EVERY_S = DAY                     # one full check per identifier per 24 h
MONTHLY_S = 30 * DAY
BROKER_RECHECK_S = 90 * DAY
ASSURANCE_WINDOW_S = 90 * DAY
CODE_TTL_S = 30 * 60
CODE_ATTEMPTS = 5
CODE_RESEND_S = 60
MAX_BODY = 512 * 1024
MAX_PER_KIND = 10
MANY_BREACHES = 5
SCANS_KEEP_S = 180 * DAY
CLOSED_KEEP_S = 365 * DAY
HIBP_GAP_S = 1.6
SKIP_CATEGORIES = {"xx NSFW xx"}       # a family app does not go looking for adult-site accounts

KINDS = ("breach", "paste", "broker", "profile", "search", "credit", "gov", "account", "phone", "google", "service", "optout")
NEEDS = ("email", "phone", "name", "city", "state", "username")
ID_KINDS = ("email", "phone", "username", "name", "city_state")
STATUSES = ("open", "fixing", "fixed", "ignored")
STATUS_ALIASES = {"done": "fixed", "i_did_this": "fixed", "not_me": "ignored", "ignore": "ignored", "fixing": "fixing"}
BROKER_STATUSES = ("found", "requested", "gone", "not_listed", "check_again")
BROKER_TO_STATUS = {"found": "open", "requested": "fixing", "gone": "fixed", "not_listed": "ignored", "check_again": "open"}
WMN_STATES = ("possible_match", "not_found", "unable_to_check", "failed")
PLAYBOOK_KINDS = ("account", "phone", "google", "credit", "gov", "search")
HIGH_DATA = ("Passwords", "Social security numbers", "Credit cards", "Bank account numbers", "Security questions and answers",
             "Government issued IDs", "Passport numbers")
ID_DATA = ("Social security numbers", "Government issued IDs", "Passport numbers", "Dates of birth")
PENALTY = {("breach", "high"): 12, ("breach", "medium"): 6, ("breach", "low"): 3, ("paste", "high"): 20,
           ("broker", "medium"): 6, ("profile", "low"): 2}
PLACEHOLDERS = {"first": "name", "last": "name", "full": "name", "city": "city", "state": "state", "state_name": "state",
                "phone": "phone", "phone_dashed": "phone", "email": "email", "username": "username"}
# dialer codes that wipe or reset a phone must never be in the catalog (the guide's phone section lists check codes only)
DESTRUCTIVE_CODES = re.compile(r"\*#\*#\d+#\*#\*|\*2767\*3855#|\*#7780#|#\*7780#|\*#\*#7780|\*#\*#2846579", re.I)

NO_KEY_NOTE = ("Breach lookups need the key: add an HIBP_API_KEY (Have I Been Pwned) on the home PC to check emails for "
               "data leaks and pastes. Everything else here still works.")
SELF_DECLARED_NOTE = ("This email is self-declared: Guardian checks it for data leaks only. It is not used to look for "
                      "accounts until it is confirmed.")
NOT_SENT_NOTE = ("Names, towns and phone numbers are never sent anywhere by Guardian. Use the People-search sites list to "
                 "open each site yourself.")
CONSENT_NEEDED = ("{who} has not turned on 'Let my circle check my exposure'. They can switch it on from their own phone "
                  "(Protect → My exposure).")
NOT_PROVEN = ("Nothing of theirs is confirmed yet, so Guardian won't check it for someone else. They can confirm their email "
              "from their own phone (My exposure → type the code).")

STATES = {"AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
          "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia",
          "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky",
          "LA": "Louisiana", "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
          "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire",
          "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina", "ND": "North Dakota",
          "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island",
          "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont",
          "VA": "Virginia", "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
          "PR": "Puerto Rico"}
STATE_BY_NAME = {v.lower(): k for k, v in STATES.items()}

EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$")
USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{2,40}$")
NAME_RE = re.compile(r"^[^\W\d_]+(?:[ '\-.][^\W\d_]+)*\.?$", re.U)
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")
URL_RE = re.compile(r"^https://[^\s{}]+$")

# ---------------- Part 7B: "Opt me out" (removal requests the member sends themselves)
LAWS_FILE = DATA / "state_privacy_laws.json"
OPTOUT_STATUSES = ("sent", "awaiting_confirmation", "confirmed", "gone", "refused", "no_reply")
OPTOUT_WAITING = ("sent", "awaiting_confirmation", "no_reply")
OPTOUT_DONE = ("confirmed", "gone")
DEFAULT_DEADLINE_DAYS = 45                 # no state law: the usual 45 days as a polite yardstick
REQUIRES = ("captcha", "email_confirm", "id_upload", "phone_confirm")
FORM_FIELDS = ("listing_url", "name", "city", "state", "email", "phone", "address", "zip", "age")
MAILTO_MAX = 2000                          # whole mailto: URL (a common safe limit); longer letters become numbered drafts
MAILTO_SAFE = "!$'()*,;:@"                 # RFC 6068 some-delims left as they are (never '+', '&', '=', '%' or a space)
MAX_LISTINGS = 5
CONFIRM_KEEP_S = 14 * DAY
OPTOUT_WATCH_S = 60 * DAY                  # the mailbox looks for confirmations for 60 days after a request
LETTER_SUBJECT = "Request to delete my personal information and opt out of its sale or sharing"
CONFIRM_RX = re.compile(r"\b(confirm|verify|verification|activate|complete|click)\w*\b.{0,80}?\b(opt[- ]?out|remov|suppress|privacy request|"
                        r"deletion|delete|do not sell)|\b(opt[- ]?out|remov\w*|suppression|privacy request|deletion)\b.{0,80}?\b(confirm|verif|activat)",
                        re.I | re.S)
REQUIRE_WORDS = {"captcha": "a 'not a robot' check (CAPTCHA)", "email_confirm": "a confirmation link sent to your email",
                 "id_upload": "a photo of an ID", "phone_confirm": "a phone call or text with a code"}
OPTOUT_SENDS_NOTE = ("Guardian never sends these for you and never fills in or submits a form. Each letter opens in your own "
                     "mail app, ready to send.")

_mounted: dict[str, Any] = {}


# ====================================================================== small helpers
def _q(store, sql: str, args: tuple = ()) -> list:
    try:
        return store.q(sql, args)
    except Exception:  # noqa: BLE001 - another module's table may not exist here
        return []


def _data_dir(deps: dict) -> Path:
    s = deps.get("settings")
    d = getattr(s, "data_dir", None) if s is not None else None
    return Path(str(d)) if d else Path(os.environ.get("DATA_DIR") or "data")


def _label(store, device: str) -> str:
    r = store.q("SELECT label FROM device_meta WHERE device=?", (device,))
    return (r[0]["label"] if r and r[0]["label"] else None) or "This family member"


def _loads(s: str | None, default=None):
    try:
        return json.loads(s) if s else default
    except (TypeError, ValueError):
        return default


# ====================================================================== identifiers: validation, masking, crypto
def normalize(kind: str, value: str) -> str:
    """The canonical form that is encrypted and hashed. Raises ValueError with a plain-English reason."""
    v = " ".join(str(value or "").split())
    if kind == "email":
        v = v.lower()
        if len(v) > 254 or not EMAIL_RE.match(v):
            raise ValueError("That does not look like an email address")
        return v
    if kind == "phone":
        digits = re.sub(r"\D", "", v)
        if len(digits) == 11 and digits.startswith("1"):
            digits = digits[1:]
        if not 8 <= len(digits) <= 15:
            raise ValueError("Enter the phone number with its area code")
        return digits
    if kind == "username":
        v = v.lstrip("@")
        if not USERNAME_RE.match(v):
            raise ValueError("A username is 2 to 40 letters, numbers, dots, dashes or underscores")
        return v
    if kind == "name":
        if not 2 <= len(v) <= 80 or not NAME_RE.match(v):
            raise ValueError("Enter your first and last name (letters only)")
        return " ".join(w[:1].upper() + w[1:] for w in v.split())
    if kind == "city_state":
        m = re.match(r"^(.{2,60}?),\s*([A-Za-z .]{2,30})$", v)
        if not m:
            raise ValueError("Enter your town and state, like: Huntsville, AL")
        city, st = m.group(1).strip(), m.group(2).strip().rstrip(".")
        code = st.upper() if st.upper() in STATES else STATE_BY_NAME.get(st.lower())
        if not code or not re.match(r"^[^\W\d_]+(?:[ '\-.][^\W\d_]+)*\.?$", city, re.U):
            raise ValueError("Enter your town and state, like: Huntsville, AL")
        return f"{' '.join(w[:1].upper() + w[1:] for w in city.split())}, {code}"
    raise ValueError("kind must be email, phone, username, name or city_state")


def mask(kind: str, v: str) -> str:
    dot = "•••"
    if kind == "email":
        local, _, dom = v.partition("@")
        return f"{local[:1]}{dot}@{dom}"
    if kind == "phone":
        return f"{dot}-{v[-4:]}"
    if kind == "username":
        return f"{v[:2]}{dot}"
    if kind == "name":
        return " ".join(f"{w[:1]}{dot}" for w in v.split()[:1] + v.split()[-1:]) if len(v.split()) > 1 else f"{v[:1]}{dot}"
    if kind == "city_state":
        city, _, st = v.rpartition(", ")
        return f"{city[:1]}{dot}, {st}"
    return dot


class Vault:
    """Fernet for identifier values plus a keyed hash (derived from the same key file) for de-duplication."""

    def __init__(self, data_dir: Path):
        from .mailbox import load_fernet
        self.fernet = load_fernet(data_dir, KEY_FILE)
        raw = (data_dir / KEY_FILE).read_bytes().strip()
        self._hkey = hashlib.sha256(b"guardian-exposure-hash:" + raw).digest()

    def enc(self, v: str) -> bytes:
        return self.fernet.encrypt(v.encode())

    def dec(self, b: bytes) -> str:
        return self.fernet.decrypt(b).decode()

    def h(self, *parts: str) -> str:
        return hmac.new(self._hkey, ":".join(parts).encode(), hashlib.sha256).hexdigest()


# ====================================================================== the catalog
_builtin_cache: dict[str, Any] = {}


def builtin() -> dict:
    """The bundled catalog file: {version, built, entries: [...], dropped: [...]}."""
    if "c" not in _builtin_cache:
        _builtin_cache["c"] = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
    return _builtin_cache["c"]


def builtin_ids() -> set[str]:
    return {e["id"] for e in builtin()["entries"]}


def _placeholders(template: str) -> list[str]:
    return re.findall(r"\{([a-z_]+)\}", template)


def needs_of(template: str) -> list[str]:
    out: list[str] = []
    for ph in _placeholders(template):
        n = PLACEHOLDERS.get(ph.removesuffix("_dash"))
        if n and n not in out:
            out.append(n)
    return out


def validate_entry(raw: Any) -> dict:
    """An owner-added catalog entry, checked against the schema. Raises ValueError(plain reason)."""
    if not isinstance(raw, dict):
        raise ValueError("Send the entry as a JSON object")
    allowed = {"id", "name", "kind", "url", "search_url_template", "optout_url", "steps", "needs", "automated", "api",
               "source", "links", "aliases", "domains", "note", "privacy_email", "privacy_email_source", "form_fields",
               "requires", "typical_days", "only_state", "email_domains"}
    extra = set(raw) - allowed
    if extra:
        raise ValueError(f"Unknown field(s): {', '.join(sorted(extra))}")
    e: dict[str, Any] = {}
    eid = str(raw.get("id", "")).strip().lower()
    if not ID_RE.match(eid):
        raise ValueError("id is 2-40 lower-case letters, numbers, dashes or underscores")
    if eid in builtin_ids():
        raise ValueError("That id belongs to a built-in entry. Built-in entries can be hidden, not replaced.")
    e["id"] = eid
    name = " ".join(str(raw.get("name", "")).split())
    if not 2 <= len(name) <= 80:
        raise ValueError("name is 2-80 characters")
    e["name"] = name
    kind = str(raw.get("kind", ""))
    if kind not in KINDS:
        raise ValueError("kind must be one of: " + ", ".join(KINDS))
    e["kind"] = kind
    for key in ("url", "optout_url", "source"):
        val = raw.get(key)
        if val in (None, "") and key != "url":
            continue
        val = str(val).strip()
        if key == "source" and not val.startswith("https://"):
            if not 2 <= len(val) <= 300:
                raise ValueError("source names where the entry comes from (the tool's own site)")
            e[key] = val
            continue
        if len(val) > 500 or not URL_RE.match(val) or not urlparse(val).hostname:
            raise ValueError(f"{key} must be a plain https:// web address")
        e[key] = val
    if "source" not in e:
        raise ValueError("source is required: the tool's own site")
    tpl = raw.get("search_url_template")
    if tpl not in (None, ""):
        tpl = str(tpl).strip()
        bad = [p for p in _placeholders(tpl) if p.removesuffix("_dash") not in PLACEHOLDERS]
        if bad:
            raise ValueError(f"Unknown placeholder(s): {', '.join(bad)}. Use " + ", ".join(sorted(PLACEHOLDERS)))
        probe = re.sub(r"\{[a-z_]+\}", "x", tpl)
        if not tpl.startswith("https://") or "{" in urlparse(tpl).netloc or len(tpl) > 500 or not urlparse(probe).hostname:
            raise ValueError("search_url_template must be an https:// address whose site part is fixed")
        e["search_url_template"] = tpl
    steps = raw.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 15 or not all(isinstance(s, str) and 2 <= len(s.strip()) <= 400 for s in steps):
        raise ValueError("steps is a list of 1-15 plain sentences")
    e["steps"] = [" ".join(s.split()) for s in steps]
    needs = raw.get("needs") or []
    if not isinstance(needs, list) or any(n not in NEEDS for n in needs):
        raise ValueError("needs may only contain: " + ", ".join(NEEDS))
    e["needs"] = sorted(set(needs) | set(needs_of(e.get("search_url_template", ""))), key=NEEDS.index)
    if raw.get("automated"):
        raise ValueError("Only Guardian's built-in checks run automatically. Add this as a link the person opens "
                         "(automated: false) — names, towns and phone numbers are never sent anywhere by Guardian.")
    e["automated"] = False
    links = raw.get("links") or []
    if not isinstance(links, list) or len(links) > 10:
        raise ValueError("links is a list of up to 10 {label, url}")
    e["links"] = []
    for li in links:
        if not isinstance(li, dict) or not URL_RE.match(str(li.get("url", ""))) or not 2 <= len(str(li.get("label", ""))) <= 80:
            raise ValueError("each link needs a label and an https:// url")
        e["links"].append({"label": str(li["label"]), "url": str(li["url"])})
    for key in ("aliases", "domains"):
        vals = raw.get(key) or []
        if not isinstance(vals, list) or len(vals) > 20 or not all(isinstance(x, str) and 1 <= len(x) <= 80 for x in vals):
            raise ValueError(f"{key} is a list of up to 20 short names")
        if vals:
            e[key] = [x.strip() for x in vals]
    if raw.get("note"):
        e["note"] = str(raw["note"])[:300]
    e.update(validate_optout_fields(raw, e))
    text = " ".join([e["name"], *e["steps"], e.get("note", "")])
    if DESTRUCTIVE_CODES.search(text):
        raise ValueError("That entry contains a phone code that can wipe or reset a phone. Guardian never lists those.")
    return e


def validate_optout_fields(raw: dict, e: dict) -> dict:
    """The Part 7B fields of a catalog entry (bundled or owner-added). Raises ValueError(plain reason)."""
    out: dict[str, Any] = {}
    pe = str(raw.get("privacy_email") or "").strip().lower()
    if pe:
        if len(pe) > 254 or not EMAIL_RE.match(pe):
            raise ValueError("privacy_email must be an email address")
        if e.get("kind") != "broker":
            raise ValueError("Only people-search sites (kind broker) take removal letters")
        src = str(raw.get("privacy_email_source") or "").strip()
        if not URL_RE.match(src) or not urlparse(src).hostname:
            raise ValueError("privacy_email_source must be the https:// page where the site publishes that address")
        out["privacy_email"], out["privacy_email_source"] = pe, src
    for key, allowed in (("form_fields", FORM_FIELDS), ("requires", REQUIRES)):
        vals = raw.get(key)
        if vals in (None, ""):
            continue
        if not isinstance(vals, list) or any(v not in allowed for v in vals):
            raise ValueError(f"{key} may only contain: " + ", ".join(allowed))
        out[key] = [v for v in allowed if v in vals]
    td = raw.get("typical_days")
    if td not in (None, ""):
        if isinstance(td, bool) or not isinstance(td, int) or not 0 <= td <= 120:
            raise ValueError("typical_days is a whole number of days, 0-120")
        out["typical_days"] = td
    st = raw.get("only_state")
    if st not in (None, ""):
        if str(st).upper() not in STATES:
            raise ValueError("only_state is a two-letter state code")
        out["only_state"] = str(st).upper()
    doms = raw.get("email_domains")
    if doms not in (None, ""):
        if not isinstance(doms, list) or len(doms) > 10 or not all(isinstance(d, str) and re.match(r"^[a-z0-9.-]+\.[a-z]{2,}$", d) for d in doms):
            raise ValueError("email_domains is a list of up to 10 domain names")
        out["email_domains"] = list(doms)
    return out


def catalog(store, include_hidden: bool = False) -> list[dict]:
    """Built-in entries plus the owner's additions, with hidden ones left out unless asked for."""
    rows = {r["id"]: r for r in store.q("SELECT id, json, hidden FROM exposure_catalog_extra")}
    out = []
    for e in builtin()["entries"]:
        hidden = bool(rows.get(e["id"]) and rows[e["id"]]["hidden"])
        if hidden and not include_hidden:
            continue
        out.append({**e, "builtin": True, "hidden": hidden})
    for rid, r in rows.items():
        if not r["json"]:
            continue
        e = _loads(r["json"], None)
        if not isinstance(e, dict) or (r["hidden"] and not include_hidden):
            continue
        out.append({**e, "builtin": False, "hidden": bool(r["hidden"])})
    return out


def catalog_counts(entries: list[dict]) -> dict:
    counts: dict[str, int] = {}
    for e in entries:
        counts[e["kind"]] = counts.get(e["kind"], 0) + 1
    return counts


def _by_id(store) -> dict[str, dict]:
    return {e["id"]: e for e in catalog(store, include_hidden=True)}


# ====================================================================== pre-filled links (built in the reply only)
def prefill_values(ids: dict[str, str]) -> dict[str, str]:
    """{kind: plaintext} -> placeholder values. Only the member's OWN identifiers ever reach here."""
    vals: dict[str, str] = {}
    if ids.get("name"):
        words = ids["name"].split()
        vals.update(first=words[0], last=words[-1] if len(words) > 1 else "", full=ids["name"])
    if ids.get("city_state"):
        city, _, st = ids["city_state"].rpartition(", ")
        vals.update(city=city, state=st, state_name=STATES.get(st, st))
    if ids.get("phone"):
        p = ids["phone"]
        vals["phone"] = p
        vals["phone_dashed"] = f"{p[:3]}-{p[3:6]}-{p[6:]}" if len(p) == 10 else p
    if ids.get("email"):
        vals["email"] = ids["email"]
    if ids.get("username"):
        vals["username"] = ids["username"]
    return {k: v for k, v in vals.items() if v}


def fill(template: str | None, vals: dict[str, str]) -> tuple[str | None, list[str]]:
    """(url, missing needs). Values are URL-quoted; *_dash joins words with '-'."""
    if not template:
        return None, []
    missing: list[str] = []

    def rep(m):
        ph = m.group(1)
        dash = ph.endswith("_dash")
        base = ph.removesuffix("_dash")
        v = vals.get(base)
        if not v:
            need = PLACEHOLDERS.get(base, base)
            if need not in missing:
                missing.append(need)
            return ""
        return quote("-".join(v.split()) if dash else v, safe="")
    url = re.sub(r"\{([a-z_]+)\}", rep, template)
    return (None, missing) if missing else (url, [])


# ====================================================================== SSRF guard + polite fetching
class Blocked(Exception):
    """A request the guard refused (private or metadata address, odd scheme or port)."""


_BAD_NETS = [ipaddress.ip_network(n) for n in ("0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
                                                 "172.16.0.0/12", "192.0.0.0/24", "192.168.0.0/16", "198.18.0.0/15",
                                                 "224.0.0.0/4", "240.0.0.0/4", "::1/128", "fc00::/7", "fe80::/10",
                                                 "ff00::/8", "fd00:ec2::254/128", "64:ff9b::/96")]
_BAD_HOST_SUFFIX = (".local", ".localhost", ".internal", ".lan", ".home.arpa", ".ts.net", ".intranet", ".corp")


def ip_allowed(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return False
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    if any(a in n for n in _BAD_NETS if n.version == a.version):
        return False
    return a.is_global and not (a.is_private or a.is_loopback or a.is_link_local or a.is_multicast or a.is_reserved
                                or a.is_unspecified)


async def _default_resolve(host: str) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return sorted({i[4][0] for i in infos})


async def guard(url: str, resolver=None) -> None:
    """Refuse anything that is not a public web address, judged on the addresses the name resolves to."""
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
        raise Blocked("only plain http(s) web addresses")
    if u.port not in (None, 80, 443):
        raise Blocked("only the normal web ports")
    host = u.hostname.lower().rstrip(".")
    if host == "localhost" or host.endswith(_BAD_HOST_SUFFIX) or "." not in host and ":" not in host:
        raise Blocked("not a public site")
    try:
        ipaddress.ip_address(host)
        ips = [host]
    except ValueError:
        try:
            ips = await call(resolver or _default_resolve, host)
        except Exception as e:  # noqa: BLE001 - DNS failure: nothing to talk to
            raise Blocked("the site's name did not resolve") from e
    if not ips or not all(ip_allowed(str(i)) for i in ips):
        raise Blocked("the site resolves to a private or reserved address")


async def fetch(client: httpx.AsyncClient, method: str, url: str, *, headers: dict | None = None, content: str | None = None,
                follow: int = 0, resolver=None) -> tuple[int, str, str]:
    """(status, body text capped at MAX_BODY, final url). Redirects are followed by hand (up to `follow`), and the guard
    runs before EVERY hop. Nothing referenced by the page (images, scripts) is ever requested."""
    for hop in range(follow + 1):
        await guard(url, resolver)
        req = client.build_request(method, url, headers=headers, content=content)
        r = await client.send(req, stream=True, follow_redirects=False)
        try:
            if r.is_redirect and hop < follow and r.headers.get("location"):
                url = str(r.url.join(r.headers["location"]))
                method, content = "GET", None
                continue
            buf = bytearray()
            async for chunk in r.aiter_bytes():
                buf += chunk
                if len(buf) >= MAX_BODY:
                    break
            return r.status_code, bytes(buf[:MAX_BODY]).decode("utf-8", "replace"), str(r.url)
        finally:
            await r.aclose()
    raise Blocked("too many redirects")


class RateLimiter:
    """At most `per_s` request starts per second, shared by every worker of one scan."""

    def __init__(self, per_s: float = REQ_PER_S, clock=time.monotonic, sleep=asyncio.sleep):
        self.gap = 1.0 / per_s if per_s > 0 else 0.0
        self.clock, self.sleep = clock, sleep
        self.next = 0.0
        self.lock = asyncio.Lock()

    async def wait(self) -> float:
        async with self.lock:
            now = self.clock()
            t = max(now, self.next)
            self.next = t + self.gap
        if t > now:
            await self.sleep(t - now)
        return t


# ====================================================================== WhatsMyName
_wmn_cache: dict[str, Any] = {}


def wmn_sites(path: Path = WMN_FILE) -> list[dict]:
    key = str(path)
    if key not in _wmn_cache:
        _wmn_cache[key] = json.loads(path.read_text(encoding="utf-8"))["sites"]
    return _wmn_cache[key]


BLOCK_CODES = {401, 403, 407, 429, 451, 503, 999}
BLOCK_MARKERS = re.compile(r"cf-chl|challenge-platform|captcha|attention required|access denied|are you a robot|"
                           r"rate limit|too many requests|unusual traffic|ddos-guard|just a moment", re.I)


def wmn_evaluate(site: dict, status: int, body: str) -> str:
    """WhatsMyName's rule: e_code + e_string = the account exists; m_code + m_string = it does not. Anything else —
    including a block, a rate limit or a page that matches both — is unable_to_check, never not_found."""
    e_hit = status == int(site.get("e_code", -1)) and str(site.get("e_string", "")) in body
    m_hit = status == int(site.get("m_code", -1)) and str(site.get("m_string", "")) in body
    if e_hit and not m_hit:
        return "possible_match"
    if m_hit and not e_hit and status not in BLOCK_CODES and not BLOCK_MARKERS.search(body[:20000] if status != 200 else ""):
        return "not_found"
    return "unable_to_check"


def wmn_request(site: dict, username: str) -> tuple[str, str, dict, str | None]:
    """(method, url, headers, body) for one site, with our honest User-Agent replacing any the dataset suggests."""
    acct = username
    for ch in str(site.get("strip_bad_char", "")):
        acct = acct.replace(ch, "")
    url = str(site["uri_check"]).replace("{account}", quote(acct, safe=""))
    headers = {k: v for k, v in (site.get("headers") or {}).items() if k.lower() not in ("user-agent", "cookie", "authorization")}
    headers["User-Agent"] = USER_AGENT
    body = site.get("post_body")
    if body:
        return "POST", url, headers, str(body).replace("{account}", acct)
    return "GET", url, headers, None


def wmn_profile_url(site: dict, username: str) -> str:
    acct = username
    for ch in str(site.get("strip_bad_char", "")):
        acct = acct.replace(ch, "")
    return str(site.get("uri_pretty") or site["uri_check"]).replace("{account}", quote(acct, safe=""))


class UsernameCheck:
    """Runs the WhatsMyName rules for ONE of the member's own usernames, politely."""

    def __init__(self, sites: list[dict] | None = None, transport=None, resolver=None, per_s: float = REQ_PER_S,
                 timeout: float = SITE_TIMEOUT_S, workers: int = 4, limiter: RateLimiter | None = None):
        self.sites = sites if sites is not None else wmn_sites()
        self.transport, self.resolver, self.timeout, self.workers = transport, resolver, timeout, workers
        self.limiter = limiter or RateLimiter(per_s)

    def eligible(self) -> tuple[list[dict], list[dict]]:
        """(sites to request, sites that list anti-automation protection: reported unable_to_check, never requested)."""
        live = [s for s in self.sites if s.get("valid", True) is not False and s.get("cat") not in SKIP_CATEGORIES
                and s.get("uri_check")]
        return [s for s in live if not s.get("protection")], [s for s in live if s.get("protection")]

    async def _one(self, client, site: dict, username: str) -> tuple[str, str]:
        method, url, headers, body = wmn_request(site, username)
        await self.limiter.wait()
        try:
            status, text, _ = await asyncio.wait_for(
                fetch(client, method, url, headers=headers, content=body, follow=0, resolver=self.resolver), self.timeout)
        except Blocked:
            return "failed", "refused by the safety check"
        except (asyncio.TimeoutError, httpx.HTTPError, OSError):
            return "failed", "no answer in time"
        return wmn_evaluate(site, status, text), ""

    async def run(self, username: str, progress=None) -> dict:
        todo, protected = self.eligible()
        out: dict[str, Any] = {"possible_match": [], "not_found": 0, "unable_to_check": [], "failed": [],
                               "checked": 0, "total": len(todo) + len(protected)}
        for s in protected:
            out["unable_to_check"].append({"site": s["name"], "why": "This site blocks automated checks. Open it yourself.",
                                           "url": wmn_profile_url(s, username)})
        queue: asyncio.Queue = asyncio.Queue()
        for s in todo:
            queue.put_nowait(s)
        async with httpx.AsyncClient(transport=self.transport, timeout=self.timeout, follow_redirects=False,
                                     headers={"User-Agent": USER_AGENT}) as client:
            async def worker():
                while True:
                    try:
                        s = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        return
                    state, why = await self._one(client, s, username)
                    out["checked"] += 1
                    if state == "possible_match":
                        out["possible_match"].append({"site": s["name"], "cat": s.get("cat"), "url": wmn_profile_url(s, username)})
                    elif state == "not_found":
                        out["not_found"] += 1
                    else:
                        out[state].append({"site": s["name"], "why": why or "The site did not give a clear answer.",
                                           "url": wmn_profile_url(s, username)})
                    if progress:
                        with contextlib.suppress(Exception):
                            progress(out["checked"], len(todo))
            await asyncio.gather(*(worker() for _ in range(max(1, self.workers))))
        out["possible_match"].sort(key=lambda x: x["site"].lower())
        return out


# ====================================================================== SMTP (only when configured)
def smtp_config(env: dict) -> dict | None:
    url, sender = (env.get("SMTP_URL") or "").strip(), (env.get("SMTP_FROM") or "").strip()
    if not url or not sender:
        return None
    u = urlparse(url)
    if u.scheme not in ("smtp", "smtps") or not u.hostname:
        return None
    return {"host": u.hostname, "port": u.port or (465 if u.scheme == "smtps" else 587), "ssl": u.scheme == "smtps",
            "user": unquote(u.username) if u.username else None, "password": unquote(u.password) if u.password else None,
            "from": sender}


def smtp_send(cfg: dict, to: str, subject: str, body: str) -> None:
    """smtplib with STARTTLS (smtp://, refuses to send in the clear) or implicit TLS (smtps://)."""
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = cfg["from"], to, subject
    msg.set_content(body)
    ctx = ssl.create_default_context()
    if cfg["ssl"]:
        with smtplib.SMTP_SSL(cfg["host"], cfg["port"], context=ctx, timeout=20) as s:
            if cfg["user"]:
                s.login(cfg["user"], cfg["password"] or "")
            s.send_message(msg)
        return
    with smtplib.SMTP(cfg["host"], cfg["port"], timeout=20) as s:
        s.ehlo()
        s.starttls(context=ctx)              # raises SMTPNotSupportedError when the server cannot do TLS
        s.ehlo()
        if cfg["user"]:
            s.login(cfg["user"], cfg["password"] or "")
        s.send_message(msg)


# ====================================================================== scoring, remediation, next steps
def severity_for_breach(data_classes: list[str]) -> str:
    return "high" if any(c in HIGH_DATA for c in data_classes or []) else "medium"


def penalty(f: dict) -> int:
    if f["status"] in ("fixed", "ignored"):
        return 0
    p = PENALTY.get((f["kind"], f["severity"]), 4)
    return p // 2 if f["status"] == "fixing" else p


def score(findings: list[dict]) -> int:
    """100 = nothing exposed. Each open finding costs points by kind and severity; one being fixed costs half;
    fixed or ignored costs nothing."""
    return max(0, 100 - sum(penalty(f) for f in findings))


def remediation(f: dict, cat: dict[str, dict], breach_count: int = 0) -> tuple[list[str], list[dict]]:
    """(steps, links) in plain English with the exact links, per finding kind."""
    d = f.get("details") or {}
    lock = cat.get("password_lockdown")
    lock_link = [{"label": "Password lockdown, step by step", "url": lock["url"]}] if lock else []
    if f["kind"] == "breach":
        site = d.get("domain")
        page = next((e for e in cat.values() if site and site in (e.get("domains") or [])), None)
        site_url = (page or {}).get("optout_url") or (page or {}).get("url") or (f"https://{site}" if site else None)
        steps = [f"Change your password for {f['title']}." + (" Use the link below to go to the site." if site_url else ""),
                 "Turn on 2-step sign-in there if it offers it.",
                 "If you used that password anywhere else, change it there too — start with your email."]
        links = ([{"label": f"Go to {site or f['title']}", "url": site_url}] if site_url else []) + lock_link
        if any(c in ID_DATA for c in d.get("data_classes") or []):
            steps.append("This leak included ID details. A free credit freeze stops anyone opening credit in your name.")
            links += [{"label": e["name"], "url": e["url"]} for k in ("equifax_freeze", "experian_freeze", "transunion_freeze")
                      if (e := cat.get(k))]
        if breach_count >= MANY_BREACHES:
            steps.append(f"This email has been in {breach_count} leaks. An email alias service (several email providers and "
                         "password managers offer one) gives each site its own address, so one leak cannot be used everywhere.")
        return steps, links
    if f["kind"] == "paste":
        return (["Do this today: change your email password.",
                 "Then change the password of any account that used the same password.",
                 "Turn on 2-step sign-in for your email, with an authenticator app if you can.",
                 "Watch for emails pretending to be a company you use — the paste may be used for scam emails."], lock_link)
    if f["kind"] == "profile":
        if f["source_id"] == "gravatar":
            e = cat.get("gravatar") or {}
            return (list(e.get("steps") or []), [{"label": "Gravatar profile settings", "url": e.get("optout_url") or e.get("url")}]
                    if e else [])
        site = d.get("site") or f["title"]
        page = next((e for e in cat.values() if e["kind"] == "profile" and site in (e.get("aliases") or [])), None)
        if page:
            steps = [f"Is this your account? If you no longer use it, delete it: {page['url']}",
                     "If it is not yours, tap 'Not me' — someone else uses the same name."]
            return steps, [{"label": f"Delete your {site} account", "url": page["url"]}] + ([{"label": "Open the account", "url": f["url"]}] if f.get("url") else [])
        steps = ["Is this your account? If you no longer use it, delete it: sign in and look in the site's settings for "
                 "'Delete account' or 'Close account'.", "If it is not yours, tap 'Not me' — someone else uses the same name."]
        return steps, ([{"label": "Open the account", "url": f["url"]}] if f.get("url") else [])
    if f["kind"] == "broker":
        e = cat.get(f["source_id"]) or {}
        return list(e.get("steps") or []), ([{"label": "Opt-out page", "url": e["optout_url"]}] if e.get("optout_url") else [])
    return [], []


# ====================================================================== Part 7B: state laws, letters, mailto drafts
_laws_cache: dict[str, Any] = {}


def state_laws() -> dict:
    """The bundled table: {built, note, california_drop, states: {CA: {law_name, short, citation, response_days, ...}}}.
    Every row was checked against the state's statute or attorney general page (source_url)."""
    if "l" not in _laws_cache:
        _laws_cache["l"] = json.loads(LAWS_FILE.read_text(encoding="utf-8"))
    return _laws_cache["l"]


def law_for(state: str | None) -> dict | None:
    return state_laws()["states"].get(str(state or "").upper()) if state else None


def deadline_days(state: str | None) -> int:
    law = law_for(state)
    return int(law["response_days"]) if law else DEFAULT_DEADLINE_DAYS


def _date(ts: int) -> str:
    t = time.localtime(int(ts))
    return f"{time.strftime('%B', t)} {t.tm_mday}, {t.tm_year}"


def _about_me(prof: dict, listings: list[str]) -> list[str]:
    where = ", ".join(x for x in (prof.get("city"), STATES.get(prof.get("state") or "", prof.get("state") or "")) if x)
    lines = [f"Name: {prof['full_name']}"] + ([f"Where I live: {where}"] if where else []) + [f"Email for your reply: {prof['email']}"]
    para = ["About me, so you can find my records:\n" + "\n".join(lines)]
    if listings:
        para.append("The listing(s) on your site that I believe are about me:\n" + "\n".join(listings))
    else:
        para.append("I may appear on your site or in records you supply to others. Please search for my name and town.")
    return para


def law_paragraph(law: dict | None, state: str | None, broker: dict) -> str:
    """The legal basis, chosen from the member's state. A law is named only when the member's state has one; the
    wording says 'to the extent it applies to your business' because coverage depends on the business, and nothing is
    threatened. Without a state law the request is voluntary and points to the site's own opt-out policy."""
    if not law:
        page = broker.get("privacy_email_source") or broker.get("optout_url") or broker.get("url")
        return ("My state does not have a general consumer privacy law that covers this, so I am asking you to honour your own "
                "published opt-out policy" + (f" ({page})" if page else "") + ". I would be grateful if you would.")
    name = f"{law['law_name']} ({law['citation']})"
    days = int(law["response_days"])
    if law.get("deletion_scope") == "provided_by_consumer":
        text = (f"I live in {law['state']}. Under the {name}, to the extent it applies to your business, I ask you to stop "
                f"selling or sharing my personal information, to delete the personal information that law covers, and to "
                f"respond within {days} days. Please delete any other information about me voluntarily.")
    else:
        text = (f"I live in {law['state']}. I am making this request under the {name}, to the extent it applies to your "
                f"business. That law asks a business to respond within {days} days of receiving a request.")
    if law.get("opt_out_sale_days"):
        text += f" A request to stop selling or sharing is to be honoured within {law['opt_out_sale_days']} {law.get('opt_out_sale_days_unit', 'days')}."
    return text


def removal_letter(broker: dict, prof: dict, listings: list[str], law: dict | None) -> dict:
    """{to, subject, body}: polite, plain, and built for this reply only (never stored)."""
    site = broker["name"]
    body = "\n\n".join([
        "Hello,",
        f"I am writing to ask {site} to delete my personal information and to stop selling or sharing it.",
        *_about_me(prof, listings),
        "Please:\n"
        "1. Delete all personal information you hold about me, including any listing or record on your site and on any "
        "site you run or supply.\n"
        "2. Stop selling or sharing my personal information, and do not add it back.\n"
        "3. Confirm in writing, to the email above, when this is done.",
        law_paragraph(law, prof.get("state"), broker),
        "Please use these details only to find and remove my records.",
        f"Thank you for your help.\n\n{prof['full_name']}",
    ])
    return {"to": broker.get("privacy_email") or "", "subject": LETTER_SUBJECT, "body": body}


def followup_letter(broker: dict, prof: dict, listings: list[str], law: dict | None, sent_ts: int) -> dict:
    site = broker["name"]
    when = _date(sent_ts)
    lawline = (f"The {law['law_name']} asks a business to respond within {int(law['response_days'])} days, and that time has "
               "now passed." if law else "")
    body = "\n\n".join(x for x in [
        "Hello,",
        f"On {when} I wrote to ask {site} to delete my personal information and to stop selling or sharing it. I have not "
        "yet had a reply confirming that this was done.",
        lawline,
        f"Please could you complete the request and confirm in writing to {prof['email']}. If you need anything more from me "
        "to find my records, please tell me what it is.",
        *_about_me(prof, listings),
        f"Thank you.\n\n{prof['full_name']}",
    ] if x)
    return {"to": broker.get("privacy_email") or "", "subject": f"Follow-up: {LETTER_SUBJECT.lower()} (first sent {when})",
            "body": body}


def _enc_len(s: str) -> int:
    return len(quote(s.replace("\n", "\r\n"), safe=MAILTO_SAFE))


def mailto_url(to: str, subject: str, body: str) -> str:
    """RFC 6068: percent-encoded, CRLF line breaks."""
    return (f"mailto:{quote(to, safe='@')}?subject={quote(subject, safe=MAILTO_SAFE)}"
            f"&body={quote(body.replace(chr(10), chr(13) + chr(10)), safe=MAILTO_SAFE)}")


def _chunks(text: str, budget: int) -> list[str]:
    """Split text into pieces whose encoded length fits the budget: at paragraphs, then lines, then words, then characters."""
    if _enc_len(text) <= budget:
        return [text]
    for sep in ("\n\n", "\n", " "):
        parts = text.split(sep)
        if len(parts) > 1:
            out, cur = [], ""
            for p in parts:
                for piece in _chunks(p, budget):
                    cand = piece if not cur else cur + sep + piece
                    if _enc_len(cand) <= budget:
                        cur = cand
                    else:
                        if cur:
                            out.append(cur)
                        cur = piece
            return out + ([cur] if cur else [])
    out, cur = [], ""
    for ch in text:
        if cur and _enc_len(cur + ch) > budget:
            out.append(cur)
            cur = ""
        cur += ch
    return out + ([cur] if cur else [])


def mailto_drafts(to: str, subject: str, body: str, limit: int = MAILTO_MAX) -> list[dict]:
    """[{subject, body, mailto}]: one draft when the whole mailto: link fits in `limit` characters, otherwise numbered
    drafts ("part 1 of 2") split at paragraph breaks, each link within the limit."""
    whole = mailto_url(to, subject, body)
    if len(whole) <= limit:
        return [{"subject": subject, "body": body, "mailto": whole}]
    cont = "(continued)\n\n"
    head = len(mailto_url(to, f"{subject} (part 99 of 99)", ""))
    budget = max(200, limit - head - _enc_len(cont))
    parts = _chunks(body, budget)
    n = len(parts)
    out = []
    for i, p in enumerate(parts, 1):
        s, b = f"{subject} (part {i} of {n})", (p if i == 1 else cont + p)
        out.append({"subject": s, "body": b, "mailto": mailto_url(to, s, b)})
    return out


def broker_domains(e: dict) -> set[str]:
    """The site's own domains: its web addresses, its privacy address and any listed in email_domains."""
    out = set(e.get("email_domains") or [])
    for u in (e.get("url"), e.get("optout_url")):
        h = urlparse(u or "").hostname
        if h:
            out.add(h.removeprefix("www."))
    if e.get("privacy_email"):
        out.add(e["privacy_email"].rsplit("@", 1)[1])
    return {d.lower() for d in out if d}


def _domain_match(host: str, domains: set[str]) -> bool:
    host = host.lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in domains)


# ====================================================================== the engine
class Exposure:
    def __init__(self, store, deps: dict):
        self.store, self.deps = store, deps
        self.env = deps.get("exposure_env") if deps.get("exposure_env") is not None else dict(os.environ)
        self.transport = deps.get("exposure_transport")
        self.resolver = deps.get("exposure_resolver")
        self.inline = bool(deps.get("exposure_inline"))
        self.per_s = float(deps.get("exposure_rate") or REQ_PER_S)
        self.hibp_gap = float(deps.get("exposure_hibp_gap_s", HIBP_GAP_S))
        self.wmn = deps.get("exposure_wmn_sites")         # tests: a fixture list; None = the bundled dataset
        self._vault: Vault | None = None
        self._tasks: set[asyncio.Task] = set()
        self._task: asyncio.Task | None = None

    # ---------------- plumbing
    @property
    def vault(self) -> Vault:
        if self._vault is None:
            self._vault = Vault(_data_dir(self.deps))
        return self._vault

    @property
    def breach(self):
        return self.deps.get("breach")

    def breach_ready(self) -> bool:
        b = self.breach
        return b is not None and bool(getattr(b, "key", ""))

    def smtp(self) -> dict | None:
        return smtp_config(self.env)

    async def _notify(self, member: str, category: str, msg: str, escalate: bool = False):
        fn = self.deps.get("notify")
        if fn:
            try:
                await call(fn, member, category, msg, escalate=escalate)
            except Exception:  # noqa: BLE001
                log.exception("exposure notify failed")

    # ---------------- consent and who may see what
    # Part 8B: consent lives in covered.py (per requester, presence-checked, revocable); exposure_consent.circle_ok is the
    # legacy switch, moved there once (circle_ok=1 -> consent for every verifier). These keep the old shapes.
    def consent(self, member: str) -> bool:
        from . import covered
        return covered.has_consent(self.store, self.deps, member)

    async def set_consent(self, member: str, on: bool, presence: str | None = None) -> dict:
        from . import covered
        await covered.legacy_switch(self.deps, member, bool(on), presence)
        return {"ok": True, "circle_ok": bool(on),
                "message": ("Your circle's verifiers can now see your exposure results (never your details themselves) and "
                            "start a check for you. You can switch this off any time." if on else
                            "Only you can see your exposure results now.")}

    def target(self, caller: str, member: str | None) -> str:
        """The member whose results the caller may act on: themselves, or another member of the caller's household
        (by circle member id only) who agreed to checks by this caller (covered.py). No count, no presence: for polling."""
        if not member or member == caller:
            return caller
        from . import covered
        return covered.permitted(self.deps, caller, member)

    async def lookup_target(self, caller: str, member: str | None, what: str, presence: str | None = None,
                            precheck=None) -> str:
        """target() plus the Part 8B lookup gate for another member: presence "covered_lookup", the daily limit, the
        subject told, the ledger for both, the abuse alarms (covered.allowed)."""
        if not member or member == caller:
            return caller
        from . import covered
        return await covered.allowed(self.deps, caller, member, what, presence, precheck=precheck)

    # ---------------- identifiers
    def _rows(self, member: str) -> list:
        return self.store.q("SELECT * FROM exposure_identifiers WHERE member=? ORDER BY id", (member,))

    def _own_row(self, member: str, ident_id: int):
        r = self.store.q("SELECT * FROM exposure_identifiers WHERE id=? AND member=?", (ident_id, member))
        if not r:
            raise HTTPException(404, "That item is not on your list")
        return r[0]

    def plain(self, member: str, proven_only: bool = False) -> dict[str, list[tuple[int, str, bool]]]:
        """{kind: [(id, plaintext, verified)]} for the member's own identifiers. Never logged, never stored elsewhere."""
        out: dict[str, list[tuple[int, str, bool]]] = {}
        for r in self._rows(member):
            if proven_only and not r["verified"]:
                continue
            try:
                out.setdefault(r["kind"], []).append((r["id"], self.vault.dec(r["value_enc"]), bool(r["verified"])))
            except Exception:  # noqa: BLE001 - a value encrypted under a lost key: unreadable, skip
                continue
        return out

    def public_identifier(self, r) -> dict:
        try:
            masked = mask(r["kind"], self.vault.dec(r["value_enc"]))
        except Exception:  # noqa: BLE001
            masked = "•••"
        return {"id": r["id"], "kind": r["kind"], "label": masked, "name": r["label"], "verified": bool(r["verified"]),
                "verified_how": r["verified_how"], "added": r["added"]}

    async def add_identifier(self, member: str, kind: str, value: str, label: str | None) -> dict:
        if kind not in ID_KINDS:
            raise HTTPException(400, "kind must be email, phone, username, name or city_state")
        try:
            norm = normalize(kind, value)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        n = self.store.q("SELECT COUNT(*) n FROM exposure_identifiers WHERE member=? AND kind=?", (member, kind))[0]["n"]
        if n >= MAX_PER_KIND:
            raise HTTPException(400, f"You already have {MAX_PER_KIND} of those. Remove one first.")
        vh = self.vault.h(kind, norm)
        existing = self.store.q("SELECT * FROM exposure_identifiers WHERE member=? AND value_hash=?", (member, vh))
        if existing:
            out = self.public_identifier(existing[0])
            out["message"] = "That is already on your list."
            return {"identifier": out, "verification": None}
        now = int(time.time())
        verified, how = (1, "own_phone") if kind != "email" else (0, "pending")
        iid = self.store.x("INSERT INTO exposure_identifiers(member,kind,value_enc,value_hash,label,verified,verified_how,added) "
                           "VALUES(?,?,?,?,?,?,?,?)", (member, kind, self.vault.enc(norm), vh,
                                                       (" ".join(str(label).split())[:40] or None) if label else None,
                                                       verified, how, now))
        verification = None
        if kind == "email":
            verification = await self.start_verification(member, iid, norm)
        row = self._own_row(member, iid)
        return {"identifier": self.public_identifier(row), "verification": verification}

    def delete_identifier(self, member: str, ident_id: int) -> dict:
        self._own_row(member, ident_id)
        self.store.x("DELETE FROM exposure_findings WHERE member=? AND identifier_id=?", (member, ident_id))
        self.store.x("DELETE FROM exposure_codes WHERE identifier_id=?", (ident_id,))
        self.store.x("DELETE FROM exposure_last WHERE identifier_id=?", (ident_id,))
        self.store.x("DELETE FROM exposure_identifiers WHERE id=? AND member=?", (ident_id, member))
        return {"ok": True, "message": "Removed, together with anything Guardian found for it."}

    # ---------------- email verification
    async def _mailbox_match(self, member: str, email: str) -> bool:
        mb = self.deps.get("mailbox")
        if mb is None or not hasattr(mb, "account_address"):
            return False
        try:
            addr = await call(mb.account_address, member)
        except Exception:  # noqa: BLE001
            return False
        return bool(addr) and hmac.compare_digest(str(addr).strip().lower(), email)

    def _mark(self, ident_id: int, verified: bool, how: str):
        self.store.x("UPDATE exposure_identifiers SET verified=?, verified_how=? WHERE id=?", (int(verified), how, ident_id))

    async def start_verification(self, member: str, ident_id: int, email: str) -> dict:
        if await self._mailbox_match(member, email):
            self._mark(ident_id, True, "mailbox")
            return {"method": "mailbox", "verified": True,
                    "message": "Confirmed: this is the mailbox connected to Guardian on this phone."}
        cfg = self.smtp()
        if cfg is None:
            self._mark(ident_id, False, "self_declared")
            return {"method": "self_declared", "verified": False,
                    "message": "Guardian cannot send email from this home PC yet, so this address is self-declared. "
                               "It is checked for data leaks only — never used to look for accounts."}
        return await self._send_code(ident_id, email, cfg)

    async def _send_code(self, ident_id: int, email: str, cfg: dict) -> dict:
        now = int(time.time())
        prev = self.store.q("SELECT sent_ts FROM exposure_codes WHERE identifier_id=?", (ident_id,))
        if prev and now - int(prev[0]["sent_ts"]) < CODE_RESEND_S:
            raise HTTPException(429, "A code was sent a moment ago. Give it a minute to arrive, and check the spam folder.")
        code = f"{secrets.randbelow(10 ** 6):06d}"
        subject = "Your Guardian code"
        body = (f"Your Guardian code is {code}.\n\nType it in the Guardian app under My exposure to confirm this email is "
                f"yours. It works for 30 minutes.\n\nIf you did not ask for this, you can ignore this email.")
        sender = self.deps.get("exposure_smtp_send")
        try:
            if sender:
                await call(sender, email, subject, body)
            else:
                await asyncio.to_thread(smtp_send, cfg, email, subject, body)
        except Exception:  # noqa: BLE001 - never log the address, the code or the SMTP password
            log.warning("exposure: verification email could not be sent")
            self._mark(ident_id, False, "self_declared")
            return {"method": "self_declared", "verified": False, "sent": False,
                    "message": "Guardian could not send the email just now, so this address is self-declared for the moment "
                               "(data-leak checks only). Try 'Send the code again' later."}
        self.store.x("INSERT OR REPLACE INTO exposure_codes(identifier_id,code_hash,expires,attempts,sent_ts) VALUES(?,?,?,0,?)",
                     (ident_id, self.vault.h("code", str(ident_id), code), now + CODE_TTL_S, now))
        self._mark(ident_id, False, "pending")
        return {"method": "email_code", "verified": False, "sent": True, "expires_in": CODE_TTL_S, "digits": 6,
                "message": f"We emailed a 6-digit code to {mask('email', email)}. Type it here to confirm the address is yours."}

    async def verify(self, member: str, ident_id: int, body: dict) -> dict:
        row = self._own_row(member, ident_id)
        if row["kind"] != "email":
            raise HTTPException(400, "Only emails need confirming")
        if row["verified"]:
            return {"verified": True, "verified_how": row["verified_how"], "message": "Already confirmed."}
        email = self.vault.dec(row["value_enc"])
        code = re.sub(r"\D", "", str(body.get("code") or ""))
        if not code:
            if body.get("resend"):
                cfg = self.smtp()
                if cfg is None:
                    raise HTTPException(409, "Guardian cannot send email from this home PC (SMTP is not set up), so the address "
                                             "stays self-declared: data-leak checks only.")
                return await self._send_code(ident_id, email, cfg)
            if await self._mailbox_match(member, email):
                self._mark(ident_id, True, "mailbox")
                return {"verified": True, "verified_how": "mailbox", "message": "Confirmed through the connected mailbox."}
            raise HTTPException(400, "Type the 6-digit code from the email")
        now = int(time.time())
        c = self.store.q("SELECT * FROM exposure_codes WHERE identifier_id=?", (ident_id,))
        if not c or int(c[0]["expires"]) < now:
            self.store.x("DELETE FROM exposure_codes WHERE identifier_id=?", (ident_id,))
            raise HTTPException(410, "That code has expired. Tap 'Send the code again'.")
        if int(c[0]["attempts"]) >= CODE_ATTEMPTS:
            self.store.x("DELETE FROM exposure_codes WHERE identifier_id=?", (ident_id,))
            raise HTTPException(429, "Too many tries. Tap 'Send the code again' for a new code.")
        if not hmac.compare_digest(c[0]["code_hash"], self.vault.h("code", str(ident_id), code)):
            self.store.x("UPDATE exposure_codes SET attempts=attempts+1 WHERE identifier_id=?", (ident_id,))
            left = CODE_ATTEMPTS - int(c[0]["attempts"]) - 1
            raise HTTPException(400, f"That code does not match. {left} tr{'ies' if left != 1 else 'y'} left.")
        self.store.x("DELETE FROM exposure_codes WHERE identifier_id=?", (ident_id,))
        self._mark(ident_id, True, "code")
        return {"verified": True, "verified_how": "code", "message": "Thank you — the email is confirmed."}

    # ---------------- findings
    def upsert_finding(self, member: str, ident_id: int, source_id: str, kind: str, title: str, url: str | None,
                       severity: str, details: dict, now: int) -> tuple[int, bool]:
        title = str(title)[:200]
        r = self.store.q("SELECT id FROM exposure_findings WHERE member=? AND identifier_id=? AND source_id=? AND kind=? AND title=?",
                         (member, ident_id, source_id, kind, title))
        if r:
            self.store.x("UPDATE exposure_findings SET url=?, severity=?, details_json=? WHERE id=?",
                         (url, severity, json.dumps(details, separators=(",", ":")), r[0]["id"]))
            return r[0]["id"], False
        fid = self.store.x("INSERT INTO exposure_findings(member,identifier_id,source_id,kind,title,url,found_ts,severity,status,status_ts,details_json) "
                           "VALUES(?,?,?,?,?,?,?,?,'open',?,?)", (member, ident_id, source_id, kind, title, (url or None) and str(url)[:500],
                                                                  now, severity, now, json.dumps(details, separators=(",", ":"))))
        return fid, True

    def findings(self, member: str) -> list[dict]:
        cat = _by_id(self.store)
        labels = {r["id"]: self.public_identifier(r)["label"] for r in self._rows(member)}
        rows = self.store.q("SELECT * FROM exposure_findings WHERE member=? ORDER BY found_ts DESC, id DESC", (member,))
        breach_counts: dict[int, int] = {}
        for r in rows:
            if r["kind"] == "breach":
                breach_counts[r["identifier_id"]] = breach_counts.get(r["identifier_id"], 0) + 1
        out = []
        for r in rows:
            d = _loads(r["details_json"], {}) or {}
            if r["kind"] == "broker" and d.get("broker_status") == "not_listed":
                continue
            f = {"id": r["id"], "kind": r["kind"], "source_id": r["source_id"], "title": r["title"], "url": r["url"],
                 "found_ts": r["found_ts"], "severity": r["severity"], "status": r["status"], "status_ts": r["status_ts"],
                 "identifier_id": r["identifier_id"] or None, "identifier_label": labels.get(r["identifier_id"]), "details": d}
            f["steps"], f["links"] = remediation(f, cat, breach_counts.get(r["identifier_id"], 0))
            out.append(f)
        return out

    def set_finding(self, member: str, fid: int, status: str) -> dict:
        status = STATUS_ALIASES.get(status, status)
        if status not in STATUSES:
            raise HTTPException(400, "status is open, fixing, fixed or ignored")
        r = self.store.q("SELECT * FROM exposure_findings WHERE id=? AND member=?", (fid, member))
        if not r:
            raise HTTPException(404, "That finding is not on your list")
        self.store.x("UPDATE exposure_findings SET status=?, status_ts=? WHERE id=?", (status, int(time.time()), fid))
        return {"ok": True, "id": fid, "status": status,
                "message": {"fixed": "Well done. That one is marked fixed.", "ignored": "Okay, Guardian will not count that one.",
                            "fixing": "Marked as in progress.", "open": "Marked as still open."}[status]}

    # ---------------- the overview
    def next_steps(self, member: str, findings: list[dict], idents: list[dict]) -> list[dict]:
        cat = _by_id(self.store)
        steps: list[dict] = []
        live = [f for f in findings if f["status"] in ("open", "fixing")]
        for f in live:
            if f["kind"] == "paste":
                steps.append({"text": "Your email was in a public paste. Change your email password today.",
                              "url": (cat.get("password_lockdown") or {}).get("url"), "finding_id": f["id"]})
                break
        if not idents:
            steps.append({"text": "Add your email so Guardian can check it for data leaks.", "action": "add_identifier"})
        for i in idents:
            if i["kind"] == "email" and not i["verified"] and i["verified_how"] == "pending":
                steps.append({"text": f"Type the code we emailed to {i['label']} to confirm it is yours.", "action": "verify",
                              "identifier_id": i["id"]})
                break
        for f in live:
            if f["kind"] == "breach" and f["severity"] == "high":
                steps.append({"text": f"Change your password for {f['title']} and turn on 2-step sign-in.",
                              "url": (f["links"][0]["url"] if f["links"] else None), "finding_id": f["id"]})
                break
        counts: dict[int, int] = {}
        for f in findings:
            if f["kind"] == "breach":
                counts[f["identifier_id"] or 0] = counts.get(f["identifier_id"] or 0, 0) + 1
        if any(n >= MANY_BREACHES for n in counts.values()):
            steps.append({"text": "One of your emails has been in many leaks. Consider an email alias service so each site gets "
                                  "its own address."})
        if any(c in ID_DATA for f in live if f["kind"] == "breach" for c in (f["details"].get("data_classes") or [])):
            e = cat.get("equifax_freeze") or cat.get("experian_freeze")
            steps.append({"text": "A leak included ID details: freeze your credit (free) at all three bureaus.",
                          "url": e["url"] if e else None})
        for f in live:
            if f["kind"] == "broker" and f["details"].get("broker_status") == "check_again":
                steps.append({"text": f"Check {f['title']} again — these sites often add people back.", "action": "brokers",
                              "finding_id": f["id"]})
                break
        for f in live:
            if f["kind"] == "broker" and f["details"].get("broker_status") == "found":
                steps.append({"text": f"Ask {f['title']} to remove your listing.", "url": (f["links"][0]["url"] if f["links"] else None),
                              "finding_id": f["id"]})
                break
        kinds = {i["kind"] for i in idents}
        if "name" in kinds and not any(f["kind"] == "broker" for f in findings):
            steps.append({"text": "Check the people-search sites for your name — open each one from the list.", "action": "brokers"})
        for f in live:
            if f["kind"] == "breach" and f["severity"] != "high":
                steps.append({"text": f"Change your password for {f['title']}.", "finding_id": f["id"],
                              "url": (f["links"][0]["url"] if f["links"] else None)})
                break
        if any(f["kind"] == "profile" and f["status"] == "open" for f in findings):
            steps.append({"text": "Look at the accounts found with your username: delete the ones you no longer use.",
                          "action": "profiles"})
        if "name" not in kinds:
            steps.append({"text": "Add your name and town to check the people-search sites.", "action": "add_identifier"})
        seen, out = set(), []
        for s in steps:
            if s["text"] not in seen:
                seen.add(s["text"])
                out.append({k: v for k, v in s.items() if v is not None})
        return out[:3]

    def last_scan(self, member: str) -> dict | None:
        r = self.store.q("SELECT id, ts, kind, result_json FROM exposure_scans WHERE member=? ORDER BY ts DESC, id DESC LIMIT 1", (member,))
        if not r:
            return None
        res = _loads(r[0]["result_json"], {}) or {}
        return {"scan_id": r[0]["id"], "ts": r[0]["ts"], "kind": r[0]["kind"], "status": res.get("status"),
                "finished": res.get("finished")}

    def overview(self, member: str, proven_only: bool = False) -> dict:
        rows = [r for r in self._rows(member) if r["verified"] or not proven_only]
        idents = [self.public_identifier(r) for r in rows]
        findings = self.findings(member)
        if proven_only:                           # someone else's view (Part 8B): proven identifiers and broker marks only
            ok = {r["id"] for r in rows}
            findings = [f for f in findings if not f["identifier_id"] or f["identifier_id"] in ok]
        live = [f for f in findings if f["status"] in ("open", "fixing")]
        summary = {"breaches": sum(1 for f in live if f["kind"] == "breach"),
                   "pastes": sum(1 for f in live if f["kind"] == "paste"),
                   "brokers_open": sum(1 for f in live if f["kind"] == "broker"),
                   "profiles": sum(1 for f in live if f["kind"] == "profile"),
                   "fixed": sum(1 for f in findings if f["status"] == "fixed")}
        notes = []
        if not self.breach_ready():
            notes.append(NO_KEY_NOTE)
        if any(i["kind"] == "email" and i["verified_how"] == "self_declared" for i in idents):
            notes.append(SELF_DECLARED_NOTE)
        return {"member": member, "score": score(findings), "summary": summary, "identifiers": idents, "findings": findings,
                "next_steps": self.next_steps(member, findings, idents), "last_scan": self.last_scan(member),
                "circle_ok": self.consent(member), "breach_lookups": self.breach_ready(), "email_codes": self.smtp() is not None,
                "notes": notes}

    # ---------------- scans
    def _due(self, member: str, ident_id: int | None, now: int, proven_only: bool = False) -> tuple[list[int], list[dict]]:
        due, skipped = [], []
        for r in self._rows(member):
            if (ident_id and r["id"] != ident_id) or (proven_only and not r["verified"]):
                continue
            last = self.store.q("SELECT last_full FROM exposure_last WHERE identifier_id=?", (r["id"],))
            t = int(last[0]["last_full"]) if last else 0
            if now - t < SCAN_EVERY_S:
                skipped.append({"identifier_id": r["id"], "next_ok": t + SCAN_EVERY_S})
            else:
                due.append(r["id"])
        return due, skipped

    def _running(self, member: str) -> int | None:
        for r in self.store.q("SELECT id, ts, result_json FROM exposure_scans WHERE member=? AND ts>=? ORDER BY id DESC",
                              (member, int(time.time()) - 3600)):
            if (_loads(r["result_json"], {}) or {}).get("status") == "running":
                return r["id"]
        return None

    def _save(self, scan_id: int, res: dict):
        self.store.x("UPDATE exposure_scans SET result_json=? WHERE id=?", (json.dumps(res, separators=(",", ":")), scan_id))

    def scan_precheck(self, member: str, ident_id: int | None = None, proven_only: bool = False) -> None:
        """The errors start_scan would raise for nothing-to-check, without starting anything (a refused check is never
        counted as a lookup)."""
        if ident_id:
            row = self._own_row(member, ident_id)
            if proven_only and not row["verified"]:
                raise HTTPException(409, NOT_PROVEN)
        if self._running(member):
            return
        due, skipped = self._due(member, ident_id, int(time.time()), proven_only)
        if not due and not skipped:
            raise HTTPException(409, NOT_PROVEN) if proven_only else HTTPException(400, "Add an email, username, phone or name first.")

    async def start_scan(self, member: str, ident_id: int | None = None, kind: str = "full", alert: bool = False,
                         proven_only: bool = False) -> tuple[int, dict]:
        """(http status, reply). 202 with the scan id; 429 when everything was checked in the last 24 hours.
        proven_only (someone else's check, Part 8B): only identifiers this module marks verified."""
        if ident_id:
            self._own_row(member, ident_id)
        if proven_only:
            self.scan_precheck(member, ident_id, True)
        running = self._running(member)
        if running:
            return 202, {"scan_id": running, "status": "running", "message": "A check is already running."}
        now = int(time.time())
        due, skipped = self._due(member, ident_id, now, proven_only)
        if not due:
            if not skipped:
                raise HTTPException(400, "Add an email, username, phone or name first.")
            nxt = min(s["next_ok"] for s in skipped)
            raise HTTPException(429, "Everything was checked in the last 24 hours. You can check again after "
                                     + time.strftime("%H:%M on %b %d", time.localtime(nxt)) + ".",
                                headers={"Retry-After": str(max(1, nxt - now))})
        res = {"status": "running", "started": now, "finished": None, "identifiers": due, "progress": {"done": 0, "total": 0},
               "found": {"breaches": 0, "pastes": 0, "profiles": 0, "new": 0}, "notes": [], "usernames": {}}
        scan_id = self.store.x("INSERT INTO exposure_scans(member,ts,kind,result_json) VALUES(?,?,?,?)",
                               (member, now, kind, json.dumps(res)))
        for i in due:
            self.store.x("INSERT OR REPLACE INTO exposure_last(identifier_id,member,last_full) VALUES(?,?,?)", (i, member, now))
        reply = {"scan_id": scan_id, "status": "running", "identifiers": len(due), "skipped": skipped}
        if self.inline:
            await self.run_scan(scan_id, member, due, alert)
            reply["status"] = (_loads(self.store.q("SELECT result_json FROM exposure_scans WHERE id=?", (scan_id,))[0]["result_json"], {}) or {}).get("status")
            return 202, reply
        try:
            t = asyncio.get_running_loop().create_task(self.run_scan(scan_id, member, due, alert))
            self._tasks.add(t)
            t.add_done_callback(self._tasks.discard)
        except RuntimeError:
            await self.run_scan(scan_id, member, due, alert)
        return 202, reply

    async def run_scan(self, scan_id: int, member: str, ident_ids: list[int], alert: bool = False) -> dict:
        res = _loads(self.store.q("SELECT result_json FROM exposure_scans WHERE id=?", (scan_id,))[0]["result_json"], {}) or {}
        now = int(time.time())
        new: list[dict] = []
        notes: list[str] = []
        try:
            rows = [r for r in self._rows(member) if r["id"] in ident_ids]
            hibp_calls = 0
            for r in rows:
                try:
                    value = self.vault.dec(r["value_enc"])
                except Exception:  # noqa: BLE001
                    continue
                if r["kind"] == "email":
                    if not self.breach_ready():
                        if NO_KEY_NOTE not in notes:
                            notes.append(NO_KEY_NOTE)
                    else:
                        if hibp_calls:
                            await asyncio.sleep(self.hibp_gap)
                        new += await self._hibp(member, r["id"], value, now, notes, res)
                        hibp_calls += 1
                    if r["verified"]:
                        new += await self._gravatar(member, r["id"], value, now, notes, res)
                    elif SELF_DECLARED_NOTE not in notes:
                        notes.append(SELF_DECLARED_NOTE)
                elif r["kind"] == "username":
                    new += await self._usernames(scan_id, member, r["id"], value, now, res)
                elif NOT_SENT_NOTE not in notes:
                    notes.append(NOT_SENT_NOTE)
            res["status"] = "done"
        except Exception:  # noqa: BLE001
            log.exception("exposure scan failed")
            res["status"] = "failed"
            notes.append("The check stopped part-way. Guardian will try again later.")
        res["notes"] = notes
        res["finished"] = int(time.time())
        res["found"]["new"] = len(new)
        self._save(scan_id, res)
        if alert:
            await self._alert(member, new)
        return res

    async def _hibp(self, member: str, iid: int, email: str, now: int, notes: list[str], res: dict) -> list[dict]:
        new = []
        try:
            breaches = await self.breach.lookup(email) or []
            pastes = await self.breach.lookup_pastes(email) if hasattr(self.breach, "lookup_pastes") else []
        except httpx.HTTPStatusError as e:
            notes.append("Have I Been Pwned is busy right now; the leak check will run again later." if e.response.status_code == 429
                         else "The leak check did not answer properly this time; it will run again later.")
            return new
        except httpx.HTTPError:
            notes.append("The leak check could not be reached this time; it will run again later.")
            return new
        for b in breaches:
            data = list(b.get("data") or [])
            details = {"date": b.get("date"), "data_classes": data, "domain": b.get("domain"), "name": b.get("name")}
            fid, is_new = self.upsert_finding(member, iid, "hibp_breaches", "breach", b.get("title") or b.get("name") or "a site",
                                              f"https://haveibeenpwned.com/PwnedWebsites#{quote(str(b.get('name') or ''))}",
                                              severity_for_breach(data), details, now)
            res["found"]["breaches"] += 1
            if is_new:
                new.append({"id": fid, "kind": "breach", "title": b.get("title") or b.get("name")})
        for p in pastes or []:
            src, pid = str(p.get("source") or "paste"), str(p.get("id") or "")
            url = f"https://pastebin.com/{quote(pid)}" if src.lower() == "pastebin" and pid else None
            title = f"{src} paste" + (f" ({p['date'][:10]})" if p.get("date") else "") + (f" {pid}" if pid and not url else "")
            fid, is_new = self.upsert_finding(member, iid, "hibp_pastes", "paste", title, url, "high",
                                              {"source": src, "date": p.get("date"), "emails": p.get("emails")}, now)
            res["found"]["pastes"] += 1
            if is_new:
                new.append({"id": fid, "kind": "paste", "title": title})
        return new

    async def _gravatar(self, member: str, iid: int, email: str, now: int, notes: list[str], res: dict) -> list[dict]:
        """Public Gravatar profile, looked up by the SHA-256 of the email (never the email itself). Only the fact that a
        profile exists and its address are kept; the picture and the profile's contents are not loaded or stored."""
        h = hashlib.sha256(email.strip().lower().encode()).hexdigest()
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=SITE_TIMEOUT_S, headers={"User-Agent": USER_AGENT}) as c:
                status, body, _ = await asyncio.wait_for(fetch(c, "GET", f"https://gravatar.com/{h}.json", follow=2,
                                                               resolver=self.resolver), SITE_TIMEOUT_S)
        except (Blocked, asyncio.TimeoutError, httpx.HTTPError, OSError):
            notes.append("Gravatar did not answer this time.")
            return []
        if status != 200:
            return []
        profile_url = f"https://gravatar.com/{h}"
        with contextlib.suppress(Exception):
            entry = (json.loads(body).get("entry") or [{}])[0]
            pu = str(entry.get("profileUrl") or "")
            if re.match(r"^https://(www\.)?gravatar\.com/[A-Za-z0-9._-]+$", pu):
                profile_url = pu
        fid, is_new = self.upsert_finding(member, iid, "gravatar", "profile", "Gravatar public profile", profile_url, "low",
                                          {"site": "Gravatar", "cat": "social"}, now)
        res["found"]["profiles"] += 1
        return [{"id": fid, "kind": "profile", "title": "Gravatar public profile"}] if is_new else []

    async def _usernames(self, scan_id: int, member: str, iid: int, username: str, now: int, res: dict) -> list[dict]:
        uc = UsernameCheck(sites=self.wmn, transport=self.transport, resolver=self.resolver, per_s=self.per_s)

        def progress(done: int, total: int):
            res["progress"] = {"done": done, "total": total}
            if done % 25 == 0:
                self._save(scan_id, res)
        out = await uc.run(username, progress)
        new = []
        for hit in out["possible_match"]:
            fid, is_new = self.upsert_finding(member, iid, f"wmn:{hit['site']}"[:80], "profile", hit["site"], hit["url"], "low",
                                              {"site": hit["site"], "cat": hit.get("cat"), "match": "possible_match"}, now)
            res["found"]["profiles"] += 1
            if is_new:
                new.append({"id": fid, "kind": "profile", "title": hit["site"]})
        res["usernames"][str(iid)] = {"possible_match": len(out["possible_match"]), "not_found": out["not_found"],
                                      "unable_to_check": [u["site"] for u in out["unable_to_check"]],
                                      "failed": [u["site"] for u in out["failed"]], "checked": out["checked"], "total": out["total"]}
        return new

    async def _alert(self, member: str, new: list[dict]):
        pastes = [n for n in new if n["kind"] == "paste"]
        breaches = [n for n in new if n["kind"] == "breach"]
        if pastes:
            await self._notify(member, "exposure_paste", "Your email showed up in a new public paste. Change your email password "
                                                         "today — open Guardian → My exposure for the steps.", escalate=True)
        if breaches:
            names = ", ".join(b["title"] for b in breaches[:3]) + (" and more" if len(breaches) > 3 else "")
            await self._notify(member, "exposure_breach", f"Your email was in a new data leak ({names}). Open Guardian → My exposure "
                                                          "for what to change.", escalate=False)

    def scan_status(self, scan_id: int) -> dict:
        r = self.store.q("SELECT * FROM exposure_scans WHERE id=?", (scan_id,))
        if not r:
            raise HTTPException(404, "No such check")
        res = _loads(r[0]["result_json"], {}) or {}
        return {"scan_id": r[0]["id"], "member": r[0]["member"], "kind": r[0]["kind"], "ts": r[0]["ts"], "status": res.get("status"),
                "started": res.get("started"), "finished": res.get("finished"), "progress": res.get("progress"),
                "found": res.get("found"), "notes": res.get("notes") or [], "usernames": res.get("usernames") or {}}

    # ---------------- people-search sites
    def _first(self, plain: dict, kind: str) -> str | None:
        return plain[kind][0][1] if plain.get(kind) else None

    def brokers(self, member: str, proven_only: bool = False) -> dict:
        """Built fresh for each reply from the member's OWN identifiers; nothing here is stored or fetched."""
        plain = self.plain(member, proven_only)
        vals = prefill_values({k: self._first(plain, k) for k in ID_KINDS})
        status_rows = {r["source_id"]: r for r in self.store.q(
            "SELECT * FROM exposure_findings WHERE member=? AND kind='broker'", (member,))}
        entries = catalog(self.store)
        out_b, out_s, paid = [], [], []
        tally = {s: 0 for s in BROKER_STATUSES}
        for e in entries:
            if e["kind"] == "broker":
                url, missing = fill(e.get("search_url_template"), vals)
                row = status_rows.get(e["id"])
                st = ((_loads(row["details_json"], {}) or {}).get("broker_status") if row else None) or "not_checked"
                if st in tally:
                    tally[st] += 1
                out_b.append({"id": e["id"], "name": e["name"], "search_url": url, "site_url": e.get("url"),
                              "optout_url": e.get("optout_url"), "steps": e.get("steps") or [], "needs": e.get("needs") or [],
                              "missing": missing, "status": st, "status_ts": row["status_ts"] if row else None,
                              "finding_id": row["id"] if row else None})
            elif e["kind"] == "search":
                url, missing = fill(e.get("search_url_template"), vals)
                out_s.append({"id": e["id"], "name": e["name"], "search_url": url, "url": e.get("url"),
                              "steps": e.get("steps") or [], "missing": missing,
                              "links": [{"label": l["label"], "url": l["url"]} for l in e.get("links") or []]})
            elif e["kind"] == "service":
                paid.append({"id": e["id"], "name": e["name"], "url": e.get("url"), "steps": e.get("steps") or []})
        checked = sum(1 for b in out_b if b["status"] != "not_checked")
        return {"brokers": out_b, "searches": out_s,
                "paid_alternatives": {"note": "Optional paid services that send the requests for you. Guardian does not endorse "
                                              "them; doing it yourself is free.", "services": paid},
                "progress": {"checked": checked, "total": len(out_b), **tally},
                "note": "These links open on your phone. Guardian never sends your name, town or phone number to these sites."}

    def set_broker(self, member: str, bid: str, status: str, listing_url: str | None = None) -> dict:
        if status not in BROKER_STATUSES:
            raise HTTPException(400, "status is found, requested, gone, not_listed or check_again")
        e = next((x for x in catalog(self.store) if x["id"] == bid and x["kind"] == "broker"), None)
        if not e:
            raise HTTPException(404, "No such people-search site in the list")
        if listing_url:
            self.add_listing(member, e, listing_url)     # used in the removal letter / form checklist (Part 7B)
        if status == "not_listed":
            self.store.x("DELETE FROM exposure_listings WHERE member=? AND broker=?", (member, bid))
        now = int(time.time())
        fid, _ = self.upsert_finding(member, 0, bid, "broker", e["name"], e.get("optout_url") or e.get("url"), "medium",
                                     {"broker_status": status}, now)
        self.store.x("UPDATE exposure_findings SET status=?, status_ts=? WHERE id=?", (BROKER_TO_STATUS[status], now, fid))
        msgs = {"found": "Noted. Open the opt-out page next and ask them to remove it.",
                "requested": "Good. Guardian will remind you to check again in 90 days — these sites often add people back.",
                "gone": "Well done. Guardian will remind you to check again in 90 days.",
                "not_listed": "Good news. Nothing to do for this one.", "check_again": "Marked to check again."}
        return {"ok": True, "id": bid, "status": status, "finding_id": fid, "message": msgs[status]}

    async def recheck_brokers(self, now: int | None = None) -> int:
        """90 days after 'requested' or 'gone', set the site back to 'check_again' and tell the member once."""
        now = int(now or time.time())
        per_member: dict[str, list[str]] = {}
        for r in self.store.q("SELECT * FROM exposure_findings WHERE kind='broker' AND status IN ('fixing','fixed') AND status_ts<=?",
                              (now - BROKER_RECHECK_S,)):
            d = _loads(r["details_json"], {}) or {}
            if d.get("broker_status") not in ("requested", "gone"):
                continue
            d["broker_status"], d["was"] = "check_again", d.get("broker_status")
            self.store.x("UPDATE exposure_findings SET status='open', status_ts=?, details_json=? WHERE id=?",
                         (now, json.dumps(d, separators=(",", ":")), r["id"]))
            per_member.setdefault(r["member"], []).append(r["title"])
        for member, names in per_member.items():
            listed = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
            await self._notify(member, "exposure_brokers", f"Time to check again: {listed}. People-search sites often add people "
                                                           "back. Open Guardian → My exposure → People-search sites.")
        return sum(len(v) for v in per_member.values())

    # ---------------- Part 7B: "Opt me out"
    def _dec(self, b) -> str | None:
        if not b:
            return None
        try:
            return self.vault.dec(b)
        except Exception:  # noqa: BLE001 - encrypted under a lost key
            return None

    def _optout_row(self, member: str) -> dict:
        r = self.store.q("SELECT * FROM exposure_optout_profile WHERE member=?", (member,))
        if not r:
            return {}
        return {k: self._dec(r[0][f"{k}_enc"]) for k in ("name", "state", "city", "email")}

    def optout_profile_plain(self, member: str) -> dict:
        """{full_name, state, city, email} for the member's own letters: the saved opt-out details, filled in from the
        member's own identifiers where nothing was saved. Plaintext — only ever placed in a no-store reply."""
        saved = self._optout_row(member)
        plain = self.plain(member)
        ident_city, ident_state = None, None
        if plain.get("city_state"):
            ident_city, _, ident_state = plain["city_state"][0][1].rpartition(", ")
        emails = plain.get("email") or []
        ident_email = next((v for _, v, ok in emails if ok), None) or (emails[0][1] if emails else None)
        return {"full_name": saved.get("name") or self._first(plain, "name"),
                "state": saved.get("state") or ident_state,
                "city": saved.get("city") or (ident_city if not saved.get("state") or saved.get("state") == ident_state else None),
                "email": saved.get("email") or ident_email}

    def optout_profile(self, member: str) -> dict:
        p = self.optout_profile_plain(member)
        law = law_for(p["state"])
        return {"profile": {"full_name": mask("name", p["full_name"]) if p["full_name"] else "",
                            "state": p["state"] or "", "state_name": STATES.get(p["state"] or "", ""),
                            "city": f"{p['city'][:1]}•••" if p["city"] else "",
                            "email_for_replies": mask("email", p["email"]) if p["email"] else ""},
                "set": bool(p["full_name"] and p["state"] and p["email"]),
                "saved": bool(self.store.q("SELECT 1 FROM exposure_optout_profile WHERE member=?", (member,))),
                "missing": [k for k, v in (("full_name", p["full_name"]), ("state", p["state"]), ("email_for_replies", p["email"])) if not v],
                "law": ({"name": law["law_name"], "short": law["short"], "response_days": law["response_days"]} if law else None),
                "deadline_days": deadline_days(p["state"])}

    def set_optout_profile(self, member: str, body: dict) -> dict:
        """Any subset of {full_name, state, city, email_for_replies}; a blank or missing field keeps what is stored."""
        cur = self._optout_row(member)
        new = dict(cur)
        try:
            if str(body.get("full_name") or "").strip():
                new["name"] = normalize("name", body["full_name"])
            if str(body.get("state") or "").strip():
                st = str(body["state"]).strip().rstrip(".")
                code = st.upper() if st.upper() in STATES else STATE_BY_NAME.get(st.lower())
                if not code:
                    raise ValueError("Choose your state, like AL or Alabama")
                new["state"] = code
            if str(body.get("city") or "").strip():
                city = " ".join(str(body["city"]).split())
                if not 2 <= len(city) <= 60 or not NAME_RE.match(city):
                    raise ValueError("Enter the name of your town or city (letters only)")
                new["city"] = " ".join(w[:1].upper() + w[1:] for w in city.split())
            if str(body.get("email_for_replies") or "").strip():
                new["email"] = normalize("email", body["email_for_replies"])
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        enc = {k: (self.vault.enc(v) if v else None) for k, v in new.items()}
        self.store.x("INSERT OR REPLACE INTO exposure_optout_profile(member,name_enc,state_enc,city_enc,email_enc,updated) "
                     "VALUES(?,?,?,?,?,?)", (member, enc.get("name"), enc.get("state"), enc.get("city"), enc.get("email"), int(time.time())))
        out = self.optout_profile(member)
        out["ok"] = True
        out["message"] = ("Saved. Your letters are ready under 'Send these requests'." if out["set"] else
                          "Saved. Add " + " and ".join({"full_name": "your full name", "state": "your state",
                                                       "email_for_replies": "an email for replies"}[m] for m in out["missing"]) +
                          " so Guardian can write your letters.")
        return out

    def delete_optout_profile(self, member: str) -> dict:
        self.store.x("DELETE FROM exposure_optout_profile WHERE member=?", (member,))
        self.store.x("DELETE FROM exposure_listings WHERE member=?", (member,))
        return {"ok": True, "message": "Your opt-out details are removed. Requests you already sent stay on the list."}

    def _listings(self, member: str) -> dict[str, list[str]]:
        out = {}
        for r in self.store.q("SELECT broker, urls_enc FROM exposure_listings WHERE member=?", (member,)):
            v = self._dec(r["urls_enc"])
            out[r["broker"]] = _loads(v, []) if v else []
        return out

    def add_listing(self, member: str, e: dict, url: str) -> None:
        """The web address of the member's own listing on that site (it holds their name, so it is encrypted)."""
        url = str(url or "").strip()
        h = urlparse(url).hostname or ""
        if not URL_RE.match(url) or len(url) > 500 or not _domain_match(h, broker_domains(e)):
            raise HTTPException(400, f"Paste the web address of your listing on {e['name']} (it starts with https://).")
        have = self._listings(member).get(e["id"], [])
        if url not in have:
            have = (have + [url])[-MAX_LISTINGS:]
        self.store.x("INSERT OR REPLACE INTO exposure_listings(member,broker,urls_enc) VALUES(?,?,?)",
                     (member, e["id"], self.vault.enc(json.dumps(have))))

    def _broker(self, bid: str) -> dict:
        e = next((x for x in catalog(self.store) if x["id"] == bid and x["kind"] == "broker"), None)
        if not e:
            raise HTTPException(404, "That site is not on the opt-out list.")
        return e

    def _requests(self, member: str) -> dict[str, dict]:
        return {r["broker"]: dict(r) for r in self.store.q("SELECT * FROM exposure_optout WHERE member=?", (member,))}

    def _confirm_url(self, member: str, e: dict) -> str:
        """A link that opens the confirmation email in the member's own mailbox (built here; the email is never kept)."""
        acc = _q(self.store, "SELECT provider FROM mail_accounts WHERE device=?", (member,))
        dom = sorted(broker_domains(e), key=len)[0] if broker_domains(e) else ""
        if acc and acc[0]["provider"] == "outlook":
            return "https://outlook.live.com/mail/0/"
        return f"https://mail.google.com/mail/u/0/#search/{quote(f'from:{dom} newer_than:14d', safe='')}"

    def _checklist(self, e: dict, prof: dict, listings: list[str]) -> list[dict]:
        vals = {"name": prof.get("full_name"), "city": prof.get("city"), "state": STATES.get(prof.get("state") or "") or prof.get("state"),
                "email": prof.get("email")}
        items: list[dict] = [{"label": "Open the opt-out page", "value": "", "kind": "open", "url": e.get("optout_url")}]
        fields = list(e.get("form_fields") or ["name", "city", "state", "email"])
        if "listing_url" in fields or listings:
            if listings:
                items += [{"label": "Paste the link to your listing", "value": u, "kind": "listing_url"} for u in listings]
            else:
                items.append({"label": "Find your listing with the search link, then copy its web address", "value": "", "kind": "listing_url"})
        words = {"name": "Your full name", "city": "Your city", "state": "Your state", "email": "Your email (for their confirmation)",
                 "phone": "Your phone number (type it yourself)", "address": "Your street address (type it yourself)",
                 "zip": "Your ZIP code (type it yourself)", "age": "Your age (type it yourself)"}
        for f in ("name", "city", "state", "email", "phone", "address", "zip", "age"):
            if f in fields:
                items.append({"label": words[f], "value": vals.get(f) or "", "kind": f})
        for req in e.get("requires") or []:
            items.append({"label": {"captcha": "Complete the 'I am not a robot' check yourself",
                                    "email_confirm": "Open the email they send and tap its confirmation link",
                                    "phone_confirm": "Answer their call or text and type the code they give you",
                                    "id_upload": "They ask for a photo of an ID: only you can decide to send one"}[req],
                          "value": "", "kind": req})
        items.append({"label": "Send the form, then tap 'I sent the form' here", "value": "", "kind": "done"})
        return items

    def optout_plan(self, member: str, only: list[str] | None = None) -> dict:
        """The member's removal queue, built fresh for this reply from their own details; letters, mailto links and the
        checklist values are never stored."""
        prof = self.optout_profile_plain(member)
        ready = bool(prof["full_name"] and prof["state"] and prof["email"])
        law = law_for(prof["state"])
        now = int(time.time())
        reqs, listings = self._requests(member), self._listings(member)
        confirms = {r["broker"]: r["ts"] for r in self.store.q("SELECT broker, ts FROM exposure_optout_confirm WHERE member=? AND ts>=?",
                                                              (member, now - CONFIRM_KEEP_S))}
        listed = {}
        for r in self.store.q("SELECT source_id, details_json FROM exposure_findings WHERE member=? AND kind='broker'", (member,)):
            listed[r["source_id"]] = (_loads(r["details_json"], {}) or {}).get("broker_status")
        brokers, confirmations = [], []
        counts = {"removed": 0, "total": 0, "sent": 0, "waiting": 0, "overdue": 0, "refused": 0}
        for e in catalog(self.store):
            if e["kind"] != "broker" or (only and e["id"] not in only):
                continue
            email_ok, form_ok = bool(e.get("privacy_email")), bool(e.get("optout_url"))
            if not (email_ok or form_ok):
                continue
            rq = reqs.get(e["id"]) or {}
            status = rq.get("status") or ""
            due = rq.get("due")
            overdue = status in OPTOUT_WAITING and (status == "no_reply" or bool(due and now > int(due)))
            mine = listings.get(e["id"], [])
            item: dict[str, Any] = {
                "id": e["id"], "name": e["name"], "method": "both" if email_ok and form_ok else "email" if email_ok else "form",
                "requires": list(e.get("requires") or []), "requires_words": [REQUIRE_WORDS[x] for x in e.get("requires") or [] if x in REQUIRE_WORDS],
                "form_fields": list(e.get("form_fields") or []), "typical_days": e.get("typical_days"),
                "status": status, "status_ts": rq.get("status_ts"), "sent_ts": rq.get("sent_ts"), "due": due,
                "days_left": (int((int(due) - now) // DAY) if due else None), "overdue": overdue,
                "followup": bool(overdue and email_ok), "listed": listed.get(e["id"]) or "not_checked", "listings": len(mine),
                "law": law["short"] if law else "", "steps": list(e.get("steps") or []),
            }
            if email_ok:
                item["privacy_email_source"] = e.get("privacy_email_source")
                if ready:
                    letter = removal_letter(e, prof, mine, law)
                    drafts = mailto_drafts(letter["to"], letter["subject"], letter["body"])
                    item.update(letter)
                    item["drafts"] = drafts
                    item["mailto"] = drafts[0]["mailto"] if len(drafts) == 1 else [d["mailto"] for d in drafts]
                else:
                    item["to"] = e["privacy_email"]
            if form_ok:
                item["form_url"] = e["optout_url"]
                item["checklist"] = self._checklist(e, prof, mine)
            if e["id"] in confirms and status not in OPTOUT_DONE + ("refused",):
                item["confirm_url"] = self._confirm_url(member, e)
                confirmations.append({"broker": e["id"], "name": e["name"], "url": item["confirm_url"], "ts": confirms[e["id"]],
                                      "title": f"Confirm your {e['name']} removal"})
            if item["listed"] != "not_listed":
                counts["total"] += 1
            counts["removed"] += status in OPTOUT_DONE
            counts["sent"] += bool(rq.get("sent_ts"))
            counts["waiting"] += status in OPTOUT_WAITING
            counts["overdue"] += overdue
            counts["refused"] += status == "refused"
            brokers.append(item)
        nationwide = []
        for e in catalog(self.store):
            if e["kind"] != "optout" or (e.get("only_state") and e["only_state"] != prof["state"]):
                continue
            n = {"id": e["id"], "name": e["name"], "url": e.get("url"), "steps": list(e.get("steps") or []),
                 "requires": list(e.get("requires") or []), "links": [{"label": l["label"], "url": l["url"]} for l in e.get("links") or []]}
            if e.get("only_state"):
                n["states"] = [e["only_state"]]
            nationwide.append(n)
        notes = [OPTOUT_SENDS_NOTE]
        if not ready:
            notes.append("Add your full name, your state and an email for replies (Opt me out → Your details) so Guardian can write the letters.")
        if law:
            notes.append(f"Your letters mention the {law['law_name']}: it asks businesses to reply within {law['response_days']} days.")
        elif prof["state"]:
            notes.append("Your state has no general consumer privacy law in Guardian's table, so the letters ask politely, "
                         "pointing to each site's own opt-out policy. Guardian waits 45 days before suggesting a follow-up.")
        return {"state": prof["state"] or "", "ready": ready,
                "missing": [k for k, v in (("full_name", prof["full_name"]), ("state", prof["state"]), ("email_for_replies", prof["email"])) if not v],
                "law": ({"name": law["law_name"], "short": law["short"], "citation": law["citation"], "response_days": law["response_days"],
                         "source_url": law["source_url"]} if law else None),
                "deadline_days": deadline_days(prof["state"]), "brokers": brokers, "nationwide": nationwide,
                "confirmations": confirmations, "progress": counts, "notes": notes}

    def set_optout_status(self, member: str, bid: str, status: str) -> dict:
        e = self._broker(bid)
        if status not in OPTOUT_STATUSES:
            raise HTTPException(400, "status is sent, awaiting_confirmation, confirmed, gone, refused or no_reply")
        now = int(time.time())
        rq = self._requests(member).get(bid) or {}
        days = deadline_days(self.optout_profile_plain(member)["state"])
        sent_ts, due, sends, told = rq.get("sent_ts"), rq.get("due"), int(rq.get("sends") or 0), int(rq.get("told") or 0)
        if status == "sent" or (status in ("awaiting_confirmation", "no_reply") and not sent_ts):
            sent_ts, due, told = now, now + days * DAY, 0          # sending again (the follow-up) restarts the clock
            sends += status == "sent"
        self.store.x("INSERT OR REPLACE INTO exposure_optout(member,broker,status,status_ts,sent_ts,due,sends,told) VALUES(?,?,?,?,?,?,?,?)",
                     (member, bid, status, now, sent_ts, due, sends, told))
        if status in OPTOUT_DONE + ("refused",):
            self.store.x("DELETE FROM exposure_optout_confirm WHERE member=? AND broker=?", (member, bid))
        # keep the people-search checklist in step (it also brings the 90-day "check again")
        if status in ("sent", "awaiting_confirmation"):
            self.set_broker(member, bid, "requested")
        elif status in OPTOUT_DONE:
            self.set_broker(member, bid, "gone")
        msgs = {"sent": f"Thank you. {e['name']} has until {_date(due)} ({days} days) to reply. Guardian will tell you if they "
                        "have not by then." if due else "Thank you.",
                "awaiting_confirmation": f"Open the email from {e['name']} and tap its confirmation link.",
                "confirmed": f"Well done. {e['name']} confirmed the removal.",
                "gone": f"Well done. Your listing on {e['name']} is gone. Guardian will remind you to check again in 90 days.",
                "refused": f"Noted. If {e['name']} said no, you can still use its opt-out form, or report it to your state attorney general.",
                "no_reply": f"Noted. A polite follow-up letter to {e['name']} is ready."}
        return {"ok": True, "id": bid, "status": status, "sent_ts": sent_ts, "due": due, "message": msgs[status]}

    def optout_followup(self, member: str, bid: str) -> dict:
        e = self._broker(bid)
        rq = self._requests(member).get(bid) or {}
        if not rq.get("sent_ts"):
            raise HTTPException(409, f"Nothing has been sent to {e['name']} yet, so there is nothing to follow up. Send the first letter first.")
        if not e.get("privacy_email"):
            raise HTTPException(409, f"{e['name']} takes requests through its own form only. Open the form again to send a new request.")
        prof = self.optout_profile_plain(member)
        if not (prof["full_name"] and prof["email"]):
            raise HTTPException(409, "Add your full name and an email for replies first (Opt me out → Your details).")
        law = law_for(prof["state"])
        letter = followup_letter(e, prof, self._listings(member).get(bid, []), law, int(rq["sent_ts"]))
        drafts = mailto_drafts(letter["to"], letter["subject"], letter["body"])
        now = int(time.time())
        return {**letter, "broker": bid, "name": e["name"], "drafts": drafts,
                "mailto": drafts[0]["mailto"] if len(drafts) == 1 else [d["mailto"] for d in drafts],
                "sent_ts": rq["sent_ts"], "due": rq.get("due"), "overdue": bool(rq.get("due") and now > int(rq["due"])),
                "message": "After you send it, tap 'Sent' again: Guardian gives them another "
                           f"{deadline_days(prof['state'])} days."}

    async def optout_overdue(self, now: int | None = None) -> int:
        """No reply by the due date: the follow-up letter appears in the plan and the member is told once."""
        now = int(now or time.time())
        per: dict[str, list[str]] = {}
        names = {e["id"]: e["name"] for e in catalog(self.store, include_hidden=True)}
        for r in self.store.q("SELECT * FROM exposure_optout WHERE status IN ('sent','awaiting_confirmation','no_reply') AND told=0 "
                              "AND due IS NOT NULL AND due<=?", (now,)):
            self.store.x("UPDATE exposure_optout SET told=1 WHERE member=? AND broker=?", (r["member"], r["broker"]))
            per.setdefault(r["member"], []).append(names.get(r["broker"], r["broker"]))
        for member, sites in per.items():
            listed = ", ".join(sites[:3]) + (f" and {len(sites) - 3} more" if len(sites) > 3 else "")
            await self._notify(member, "exposure_optout", f"No reply yet from {listed} about removing your information. A polite "
                                                          "follow-up letter is ready: open Guardian → My exposure → Opt me out.")
        self.store.x("DELETE FROM exposure_optout_confirm WHERE ts<?", (now - CONFIRM_KEEP_S,))
        return sum(len(v) for v in per.values())

    # ---------------- the confirmation catcher (mailbox.py hands over messages in memory; only broker id + time is kept)
    def _pending(self, member: str, now: int) -> list[dict]:
        ids = [r["broker"] for r in self.store.q("SELECT broker FROM exposure_optout WHERE member=? AND status IN ('sent','awaiting_confirmation') "
                                                 "AND status_ts>=?", (member, now - OPTOUT_WATCH_S))]
        cat = _by_id(self.store)
        return [cat[i] for i in ids if i in cat]

    async def catch_confirmations(self, member: str, msgs: list[dict], now: int | None = None) -> int:
        """Messages from a pending broker's own domain whose subject or preview asks to confirm an opt-out: a
        'Confirm your <broker> removal' item, status → awaiting_confirmation. Only when the connected mailbox is the
        address the member gave for replies. Nothing of the message is kept."""
        now = int(now or time.time())
        pending = self._pending(member, now)
        if not pending or not msgs:
            return 0
        reply_to = self.optout_profile_plain(member)["email"]
        mb = self.deps.get("mailbox")
        if not reply_to or mb is None or not hasattr(mb, "account_address"):
            return 0
        try:
            addr = await call(mb.account_address, member)
        except Exception:  # noqa: BLE001
            return 0
        if not addr or not hmac.compare_digest(str(addr).strip().lower(), reply_to):
            return 0
        hits = 0
        for m in msgs:
            sender = str(m.get("from") or "")
            mm = re.search(r"@([A-Za-z0-9.-]+)", sender)
            host = (mm.group(1) if mm else "").lower()
            text = f"{m.get('subject') or ''}\n{m.get('snippet') or ''}"
            e = next((x for x in pending if host and _domain_match(host, broker_domains(x))), None)
            if not e or not CONFIRM_RX.search(text):
                continue
            first = not self.store.q("SELECT 1 FROM exposure_optout_confirm WHERE member=? AND broker=?", (member, e["id"]))
            self.store.x("INSERT OR REPLACE INTO exposure_optout_confirm(member,broker,ts) VALUES(?,?,?)", (member, e["id"], now))
            self.store.x("UPDATE exposure_optout SET status='awaiting_confirmation', status_ts=? WHERE member=? AND broker=? AND status='sent'",
                         (now, member, e["id"]))
            hits += 1
            if first:
                await self._notify(member, "exposure_optout", f"{e['name']} sent you an email to confirm your removal. Open it and tap "
                                                              "its confirmation link (Guardian → My exposure → Opt me out has a shortcut).")
        return hits

    # ---------------- playbooks
    def playbooks(self) -> dict:
        out: dict[str, list] = {k: [] for k in PLAYBOOK_KINDS}
        for e in catalog(self.store):
            if e["kind"] in out:
                out[e["kind"]].append({"id": e["id"], "name": e["name"], "url": e.get("url"), "steps": e.get("steps") or [],
                                       "links": [{"label": l["label"], "url": l["url"]} for l in e.get("links") or []],
                                       "has_search": bool(e.get("search_url_template"))})
        return out

    # ---------------- background: monthly re-scan, broker re-checks, purge
    def start(self):
        if self._task is not None:
            return
        try:
            self._task = asyncio.get_running_loop().create_task(self._loop())
        except RuntimeError:
            self._task = None

    async def stop(self):
        for t in list(self._tasks) + ([self._task] if self._task else []):
            t.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        self._task = None
        self._tasks.clear()

    async def _loop(self):
        await asyncio.sleep(300)
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("exposure worker tick failed")
            await asyncio.sleep(3600)

    async def tick(self, now: int | None = None) -> dict:
        now = int(now or time.time())
        rescanned = 0
        members = [r["member"] for r in self.store.q("SELECT DISTINCT member FROM exposure_last")]
        for m in members:
            rows = self.store.q("SELECT identifier_id FROM exposure_last WHERE member=? AND last_full>0 AND last_full<=?",
                                (m, now - MONTHLY_S))
            ids = [r["identifier_id"] for r in rows if self.store.q("SELECT 1 FROM exposure_identifiers WHERE id=?", (r["identifier_id"],))]
            if not ids or self._running(m):
                continue
            res = {"status": "running", "started": now, "finished": None, "identifiers": ids, "progress": {"done": 0, "total": 0},
                   "found": {"breaches": 0, "pastes": 0, "profiles": 0, "new": 0}, "notes": [], "usernames": {}}
            sid = self.store.x("INSERT INTO exposure_scans(member,ts,kind,result_json) VALUES(?,?,?,?)", (m, now, "monthly", json.dumps(res)))
            for i in ids:
                self.store.x("UPDATE exposure_last SET last_full=? WHERE identifier_id=?", (now, i))
            await self.run_scan(sid, m, ids, alert=True)
            rescanned += 1
        rechecked = await self.recheck_brokers(now)
        overdue = await self.optout_overdue(now)
        self.purge(now)
        return {"rescanned": rescanned, "brokers_rechecked": rechecked, "optout_overdue": overdue}

    def purge(self, now: int | None = None):
        now = int(now or time.time())
        self.store.x("DELETE FROM exposure_codes WHERE expires<?", (now,))
        self.store.x("DELETE FROM exposure_scans WHERE ts<? AND id NOT IN (SELECT MAX(id) FROM exposure_scans GROUP BY member)",
                     (now - SCANS_KEEP_S,))
        self.store.x("DELETE FROM exposure_findings WHERE status IN ('fixed','ignored') AND kind<>'broker' AND status_ts<?",
                     (now - CLOSED_KEEP_S,))
        self.store.x("DELETE FROM exposure_last WHERE identifier_id NOT IN (SELECT id FROM exposure_identifiers)")


class OptoutWatcher:
    """Registered with the mailbox worker: while a member has removal requests waiting, the worker also looks (read-only,
    headers and preview only) for mail from those brokers' own domains and hands it here in memory."""
    name = "optout"

    def __init__(self, ex: Exposure):
        self.ex = ex

    def _domains(self, device: str) -> list[str]:
        return sorted({d for e in self.ex._pending(device, int(time.time())) for d in broker_domains(e)})

    def wants(self, device: str) -> bool:
        return bool(self._domains(device))

    def gmail_query(self, device: str) -> str:
        return "newer_than:1d from:(" + " OR ".join(self._domains(device)) + ")"

    def graph_search(self, device: str) -> str:
        return " OR ".join(f"from:{d}" for d in self._domains(device))

    async def handle(self, device: str, provider: str, msgs: list[dict], now: int) -> int:
        return await self.ex.catch_confirmations(device, msgs, now)


# ====================================================================== family dashboard (counts only) + assurance
def checked_recently(store, member: str, now: int | None = None) -> bool:
    """For the assurance accounts layer: a finished exposure check in the last 90 days."""
    now = int(now or time.time())
    for r in _q(store, "SELECT result_json FROM exposure_scans WHERE member=? AND ts>=?", (member, now - ASSURANCE_WINDOW_S)):
        if (_loads(r["result_json"], {}) or {}).get("status") == "done":
            return True
    return False


def summary(store, household: str) -> dict:
    """Counts only — never an identifier, a site or a name."""
    deps = _mounted.get("deps") or {}
    members = {r["member"] for r in _q(store, "SELECT DISTINCT member FROM exposure_identifiers")}
    members = {m for m in members if household_for(deps, m) == household}
    out = {"members": len(members), "breaches": 0, "pastes": 0, "brokers_open": 0, "profiles": 0, "fixed": 0, "last_scan": None}
    for m in members:
        for r in store.q("SELECT kind, status, COUNT(*) n FROM exposure_findings WHERE member=? GROUP BY kind, status", (m,)):
            if r["status"] == "fixed":
                out["fixed"] += r["n"]
            if r["status"] in ("open", "fixing"):
                key = {"breach": "breaches", "paste": "pastes", "broker": "brokers_open", "profile": "profiles"}.get(r["kind"])
                if key:
                    out[key] += r["n"]
        t = store.q("SELECT MAX(ts) t FROM exposure_scans WHERE member=?", (m,))[0]["t"]
        if t and (out["last_scan"] is None or t > out["last_scan"]):
            out["last_scan"] = t
    out["optout"] = optout_counts(store, deps, household)
    return out


def optout_counts(store, deps: dict, household: str, now: int | None = None) -> dict:
    """Opt me out for the family page: counts only (never a site, a name or a letter)."""
    now = int(now or time.time())
    out = {"sent": 0, "confirmed": 0, "overdue": 0, "gone": 0, "refused": 0, "waiting": 0}
    for r in _q(store, "SELECT member, status, sent_ts, due FROM exposure_optout"):
        if household_for(deps, r["member"]) != household:
            continue
        out["sent"] += bool(r["sent_ts"])
        if r["status"] in ("confirmed", "gone", "refused"):
            out[r["status"]] += 1
        if r["status"] in OPTOUT_WAITING:
            out["waiting"] += 1
            out["overdue"] += r["status"] == "no_reply" or bool(r["due"] and now > int(r["due"]))
    return out


# ====================================================================== routes
def mount(r, deps: dict) -> Exposure:
    store, device_auth, require_auth = deps["store"], deps["device_auth"], deps["require_auth"]
    store.ensure(SCHEMA)
    _mounted["deps"] = deps
    ex = Exposure(store, deps)
    deps.setdefault("exposure", ex)
    mb = deps.get("mailbox")                     # mailbox.py is mounted first; it hands the catcher messages in memory
    if mb is not None and hasattr(mb, "add_watcher"):
        mb.add_watcher(OptoutWatcher(ex))
    either = device_or_admin(device_auth, require_auth)
    no_store = {"Cache-Control": "no-store"}

    @r.get("/api/f/exposure")
    async def exposure_get(member: str | None = None, device: str = Depends(device_auth),
                           x_guardian_presence: str | None = Header(default=None)):
        store.touch_device(device)
        who = await ex.lookup_target(device, member, "results", x_guardian_presence)      # Part 8B gate for someone else
        return JSONResponse(ex.overview(who, proven_only=who != device), headers=no_store)

    @r.post("/api/f/exposure/identifiers")
    async def exposure_add(body: dict = Body(...), device: str = Depends(device_auth)):
        if body.get("member") not in (None, "", device):
            raise HTTPException(403, "You can only add your own details, from your own phone.")
        store.touch_device(device)
        return await ex.add_identifier(device, str(body.get("kind", "")), str(body.get("value", "")), body.get("label"))

    @r.post("/api/f/exposure/identifiers/{ident_id}/verify")
    async def exposure_verify(ident_id: int, body: dict = Body(default={}), device: str = Depends(device_auth)):
        return await ex.verify(device, ident_id, body or {})

    @r.delete("/api/f/exposure/identifiers/{ident_id}")
    async def exposure_del(ident_id: int, device: str = Depends(device_auth)):
        return ex.delete_identifier(device, ident_id)

    @r.post("/api/f/exposure/scan")
    async def exposure_scan(body: dict = Body(default={}), device: str = Depends(device_auth),
                            x_guardian_presence: str | None = Header(default=None)):
        iid = (body or {}).get("identifier_id")
        iid = int(iid) if iid else None
        member = await ex.lookup_target(device, (body or {}).get("member"), "scan", x_guardian_presence,
                                        precheck=lambda who: ex.scan_precheck(who, iid, True))
        code, reply = await ex.start_scan(member, iid, proven_only=member != device)
        return JSONResponse(reply, status_code=code)

    @r.get("/api/f/exposure/scan/{scan_id}")
    async def exposure_scan_get(scan_id: int, device: str = Depends(device_auth)):
        st = ex.scan_status(scan_id)
        if st["member"] != device:
            try:
                ex.target(device, st["member"])
            except HTTPException:
                raise HTTPException(404, "No such check") from None
        return st

    @r.post("/api/f/exposure/findings/{fid}")
    async def exposure_finding(fid: int, body: dict = Body(...), device: str = Depends(device_auth)):
        return ex.set_finding(device, fid, str(body.get("status", "")))

    @r.get("/api/f/exposure/brokers")
    async def exposure_brokers(member: str | None = None, device: str = Depends(device_auth),
                               x_guardian_presence: str | None = Header(default=None)):
        who = await ex.lookup_target(device, member, "brokers", x_guardian_presence)      # link-outs only, never fetched
        return JSONResponse(ex.brokers(who, proven_only=who != device), headers=no_store)

    @r.post("/api/f/exposure/brokers/{bid}")
    async def exposure_broker_set(bid: str, body: dict = Body(...), device: str = Depends(device_auth)):
        return ex.set_broker(device, bid, str(body.get("status", "")), body.get("listing_url") or body.get("profile_url"))

    # ---------------- Part 7B: Opt me out (own data only; letters are built in the reply and never stored)
    def own(device: str, member: str | None) -> str:
        if member not in (None, "", device):
            raise HTTPException(403, "Removal requests are only for your own details, from your own phone.")
        return device

    @r.get("/api/f/exposure/optout/profile")
    async def optout_profile_get(member: str | None = None, device: str = Depends(device_auth)):
        return JSONResponse(ex.optout_profile(own(device, member)), headers=no_store)

    # Part 8: a phone with a fingerprint key confirms opt-out profile edits (X-Guardian-Presence); without one, as before
    from . import identity as identity_mod
    optout_presence = identity_mod.require_presence(deps, "optout_profile")

    @r.post("/api/f/exposure/optout/profile")
    async def optout_profile_set(body: dict = Body(default={}), device: str = Depends(device_auth),
                                 pres: dict = Depends(optout_presence)):
        store.touch_device(device)
        out = ex.set_optout_profile(own(device, (body or {}).get("member")), body or {})
        identity_mod.record_presence(store, pres, "opt-out details", "changed")
        return JSONResponse({**out, "presence": pres["presence"]}, headers=no_store)

    @r.delete("/api/f/exposure/optout/profile")
    async def optout_profile_del(device: str = Depends(device_auth), pres: dict = Depends(optout_presence)):
        out = ex.delete_optout_profile(device)
        identity_mod.record_presence(store, pres, "opt-out details", "removed")
        return {**out, "presence": pres["presence"]}

    @r.post("/api/f/exposure/optout/plan")
    async def optout_plan(body: dict = Body(default={}), device: str = Depends(device_auth)):
        body = body or {}
        only = body.get("brokers")
        only = [str(x) for x in only][:100] if isinstance(only, list) and only else None
        return JSONResponse(ex.optout_plan(own(device, body.get("member")), only), headers=no_store)

    @r.get("/api/f/exposure/optout/followup/{bid}")
    async def optout_followup(bid: str, device: str = Depends(device_auth)):
        return JSONResponse(ex.optout_followup(device, bid), headers=no_store)

    @r.post("/api/f/exposure/optout/{bid}/status")
    async def optout_status(bid: str, body: dict = Body(...), device: str = Depends(device_auth)):
        return ex.set_optout_status(own(device, (body or {}).get("member")), bid, str((body or {}).get("status", "")))

    @r.get("/api/f/exposure/consent")
    async def exposure_consent_get(device: str = Depends(device_auth)):
        return {"circle_ok": ex.consent(device)}

    @r.post("/api/f/exposure/consent")
    async def exposure_consent_set(body: dict = Body(...), device: str = Depends(device_auth),
                                   x_guardian_presence: str | None = Header(default=None)):
        return await ex.set_consent(device, bool(body.get("circle_ok")), x_guardian_presence)   # on: presence "covered_consent"

    @r.get("/api/f/exposure/playbooks")
    async def exposure_playbooks(_: str | None = Depends(either)):
        return ex.playbooks()

    @r.get("/api/f/exposure/catalog")
    async def exposure_catalog(me: str | None = Depends(either)):
        entries = catalog(store, include_hidden=me is None)
        b = builtin()
        out = {"entries": entries, "counts": catalog_counts(entries), "built": b.get("built"), "kinds": list(KINDS),
               "placeholders": sorted(PLACEHOLDERS)}
        if me is None:
            out["dropped"] = [{k: d.get(k) for k in ("id", "name", "kind", "tried", "reason", "status", "checked")} for d in b.get("dropped", [])]
        return out

    @r.post("/api/admin/exposure/catalog")
    async def exposure_catalog_add(body: dict = Body(...), _: Any = Depends(require_auth)):
        try:
            e = validate_entry(body)
        except ValueError as err:
            raise HTTPException(400, str(err)) from None
        prev = store.q("SELECT hidden FROM exposure_catalog_extra WHERE id=?", (e["id"],))
        store.x("INSERT OR REPLACE INTO exposure_catalog_extra(id,json,hidden) VALUES(?,?,?)",
                (e["id"], json.dumps(e, separators=(",", ":")), prev[0]["hidden"] if prev else 0))
        return {"ok": True, "entry": e, "replaced": bool(prev)}

    @r.post("/api/admin/exposure/catalog/{eid}/hide")
    async def exposure_catalog_hide(eid: str, body: dict = Body(default={}), _: Any = Depends(require_auth)):
        hidden = bool((body or {}).get("hidden", True))
        rows = store.q("SELECT json FROM exposure_catalog_extra WHERE id=?", (eid,))
        if eid not in builtin_ids() and not (rows and rows[0]["json"]):
            raise HTTPException(404, "No such catalog entry")
        if rows:
            store.x("UPDATE exposure_catalog_extra SET hidden=? WHERE id=?", (int(hidden), eid))
        else:
            store.x("INSERT INTO exposure_catalog_extra(id,json,hidden) VALUES(?,NULL,?)", (eid, int(hidden)))
        return {"ok": True, "id": eid, "hidden": hidden, "builtin": eid in builtin_ids()}

    return ex
