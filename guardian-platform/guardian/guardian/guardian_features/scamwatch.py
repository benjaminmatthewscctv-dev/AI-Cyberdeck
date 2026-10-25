"""Scam watch (Part 8B, module E): spot a scam site before a family member reaches it.

Strictly READ-ONLY toward suspicious sites. Guardian never generates identity data of any kind, never types anything
into a site, never submits a form, and never fetches a suspicious page from the home IP. What a page asks for comes
only from urlscan.io's *unlisted* scan of it (the scan result and its DOM snapshot, both read from urlscan.io's API).
The DOM is untrusted data: it is parsed by rules only and never shown to an AI model.

Two parts:
  * Lookalike watch: new certificates in Certificate Transparency (crt.sh JSON, budgeted, cached) for the names of
    the household's real sites (official directory `site`s, heuristics BRANDS, sites the admin adds) plus exact
    checks of spelling permutations of those sites. A NEW lookalike (its first certificate is recent) is blocked in
    Guardian DNS (guardian_db.add_override(domain, "block", None, ttl)), the household is told once, and the admin
    can unblock it. A domain in heuristics.ALL_OFFICIAL, the official directory, the watch list, or .gov/.mil/.edu is
    never blocked.
  * Safe-look report: what the page asks for (SSN, card, CVV, one-time code, gift card, password, date of birth, ID
    photo), where each form sends it (same site, another domain, a chat-bot API, a paste site), the brand it shows
    versus its real domain, and the domain's age (RDAP + Wayback). One plain verdict ("This page asks for your Social
    Security number and sends it to another website.") and drafted report links (Google Safe Browsing, Netcraft,
    the registrar's abuse contact from RDAP) that the member opens and submits themselves.

Routes (bearer device token unless noted; member = the phone asking):
    POST /api/f/scamwatch/report {url}
        -> 202 {id, status: "pending", url, host, poll, message, created}
        -> 200 a finished report (the real site, a fresh household report reused, or no urlscan key: domain-only)
        -> 400 {detail} bad / private link | 429 {detail} too many today | 502/503 {message, detail} urlscan trouble
    GET  /api/f/scamwatch/report/{id}   (the asker only; anyone else 404)
        -> {id, status: pending|done|failed, url, host, created, scanned, official, asks: [{kind, label, strong}],
            sends_to: [{host, kind: same_site|other_domain|chat_bot|paste_site, carries: [kind]}],
            brand_vs_domain: {brand, official_sites, page_domain, matches, seen_in} | null,
            age_days, age_source: registration|archive|null, first_seen, verdict, level: scam_likely|caution|looks_ok,
            score, reasons, advice, report_links: [{kind, label, url, paste?, note}], screenshot_url}
    GET  /api/f/scamwatch/lookalikes    (device or admin)
        -> {lookalikes: [{domain, looks_like, source: ct|spelling, reason, found, first_cert, status: blocked|
            unblocked|watching, expires}], watching: {sites, household: [domain]}, last_run, next_run}
    POST /api/admin/scamwatch/lookalikes/{domain}/unblock   (admin)  -> {domain, status: "unblocked"} | 404
    POST /api/admin/scamwatch/watch {extra_domains: [domain], replace?: bool}   (admin)
        -> {household: [domain], watching: n, refused: [text]}
    POST /api/admin/scamwatch/run       (admin) -> {queries, new_blocks: [domain], failed, ran_at}

Background worker (start/stop with the app): first look 10 minutes after start, then once a day (the last run time
is kept in the database, so a restart doesn't run it twice). Each run spends at most SCAMWATCH_CT_PER_DAY crt.sh
requests (default 40): half for name searches (each name re-searched every 3 days), the rest for spelling
permutations (each re-checked every 30 days). Three crt.sh failures in a row end the run early.

Link checker: a raise-only signal (Checker.link_signals) adds points for a blocked lookalike or a page a household
safe-look report found risky in the last 30 days. Reply key: scamwatch.

Ledger: every report, automatic block, unblock and watch-list change goes to the identity action ledger.
Family dashboard summary: counts only.

Optional deps: guardian_db, shield (shield_tools.Shield), identity_ledger, scamwatch_transport (httpx transport for
crt.sh + RDAP; falls back to shield_transport), scamwatch_now (clock), scamwatch_pace (seconds between crt.sh calls),
scamwatch_ct_per_run (budget override), scamwatch_directory (callable -> official directory, tests).
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

import httpx
from fastapi import Body, Depends, HTTPException
from fastapi.responses import JSONResponse

from .. import heuristics
from ..domains import SHARED_HOSTING, registered_domain, split as split_domain
from . import checker as checker_mod
from . import shield_tools as st
from .common import call, device_or_admin, household_for

log = logging.getLogger("guardian.features.scamwatch")

SCHEMA = """
CREATE TABLE IF NOT EXISTS scamwatch_reports (
    id TEXT PRIMARY KEY, member TEXT NOT NULL, household TEXT NOT NULL, created INTEGER NOT NULL,
    updated INTEGER NOT NULL, url TEXT NOT NULL, host TEXT NOT NULL, scan_id TEXT, status TEXT NOT NULL,
    polls INTEGER NOT NULL DEFAULT 0, score INTEGER, level TEXT, result TEXT);
CREATE INDEX IF NOT EXISTS ix_scamwatch_reports_member ON scamwatch_reports(member, created);
CREATE INDEX IF NOT EXISTS ix_scamwatch_reports_host ON scamwatch_reports(host, status);
CREATE TABLE IF NOT EXISTS scamwatch_lookalikes (
    domain TEXT PRIMARY KEY, household TEXT NOT NULL DEFAULT 'home', looks_like TEXT NOT NULL, source TEXT NOT NULL,
    reason TEXT, first_cert INTEGER, found INTEGER NOT NULL, status TEXT NOT NULL, override_id INTEGER,
    expires INTEGER, notified INTEGER NOT NULL DEFAULT 0, updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS scamwatch_watch (
    domain TEXT PRIMARY KEY, household TEXT NOT NULL DEFAULT 'home', added INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS scamwatch_ct (
    query TEXT PRIMARY KEY, kind TEXT NOT NULL, checked INTEGER NOT NULL, hits INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS scamwatch_state (k TEXT PRIMARY KEY, v TEXT);
"""

DAY = 86400
USER_AGENT = "GuardianScamWatch/1.0 (household safety check; read-only)"
URLSCAN_DOM = "https://urlscan.io/dom/{uuid}/"
CRTSH = "https://crt.sh/?q={q}&output=json"
RDAP_URL = "https://rdap.org/domain/{domain}"
GSB_REPORT = "https://safebrowsing.google.com/safebrowsing/report_phish/?url={url}"
NETCRAFT_REPORT = "https://report.netcraft.com/report"
ICANN_LOOKUP = "https://lookup.icann.org/en/lookup?name={domain}"

REPORT_REUSE_S = 6 * 3600          # a household report of the same link this recent is reused (no new scan)
REPORTS_PER_DAY = 30               # per member
PENDING_GIVE_UP_S = 15 * 60
DOM_TRIES = 4                      # result done but DOM not there yet: polls before finishing without it
MAX_DOM = 2_000_000
MAX_FIELDS = 400
SIGNAL_DAYS = 30
SIGNAL_CAP = 50

CT_PER_RUN = max(2, int(os.environ.get("SCAMWATCH_CT_PER_DAY", "40") or 40))
CT_TIMEOUT = 25.0
CT_MAX_BYTES = 16 * 1024 * 1024
CT_FAILS_STOP = 3
LABEL_RECHECK_S = 3 * DAY
PERM_RECHECK_S = 30 * DAY
NEW_DAYS = 60                      # a lookalike is "new" when its first certificate is this recent
BLOCK_TTL_S = 180 * DAY
MIN_CT_LABEL = 5                   # shorter names match too much of the internet to search for
MIN_PERM_LABEL = 4
NOTIFY_PER_RUN = 5
RUN_EVERY_S = DAY
FIRST_RUN_DELAY_S = 600
RDAP_TTL_S = 7 * DAY
RDAP_PER_HOUR = 30

NEVER_BLOCK_TLDS = {"gov", "mil", "edu"}
BRAND_CATS = {"impersonation", "fake_support", "remote_access", "credential_harvest", "payment_scam"}
EXTRA_LURES = {"bank", "banking", "online", "pay", "card", "credit", "fcu", "member", "members", "portal", "access",
               "benefits", "refund", "gov", "usa", "us", "official", "secure", "login", "verify", "alert"}
# hosts on an official company domain where anyone can publish a page: never "the real site"
USER_CONTENT = ("sites.google.com", "docs.google.com", "forms.gle", "script.google.com", "drive.google.com",
                "storage.googleapis.com", "googleusercontent.com", "amazonaws.com", "azureedge.net", "sharepoint.com",
                "dropboxusercontent.com", "1drv.ms", "onedrive.live.com", "windows.net", "forms.office.com")
CHAT_BOT_HOSTS = {"api.telegram.org", "discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com",
                  "hooks.slack.com", "api.whatsapp.com"}
PASTE_SITES = {"pastebin.com", "paste.ee", "hastebin.com", "ghostbin.com", "ghostbin.co", "rentry.co", "rentry.org",
               "dpaste.com", "dpaste.org", "paste.rs", "controlc.com", "justpaste.it", "pastes.io", "privatebin.net",
               "0bin.net", "paste2.org", "textbin.net", "pastelink.net", "ideone.com"}
CHAT_BOT_IN_SCRIPT = re.compile(r"https?://(api\.telegram\.org)/bot|https?://((?:ptb\.|canary\.)?discord(?:app)?\.com)"
                                r"/api/webhooks|https?://(hooks\.slack\.com)/", re.I)

ASK_LABELS = {"ssn": "Social Security number", "card": "card number", "cvv": "card security code (CVV)",
              "otp": "one-time code", "gift_card": "gift card numbers", "password": "password",
              "dob": "date of birth", "id_photo": "photo of your ID"}
ASK_ORDER = ("ssn", "id_photo", "otp", "gift_card", "card", "cvv", "password", "dob")
STRONG_ASKS = {"ssn", "id_photo", "otp", "gift_card"}          # asked where they are never needed
ASK_POINTS = {"ssn": 35, "id_photo": 30, "otp": 30, "gift_card": 35, "cvv": 12, "card": 8, "password": 5, "dob": 10}
ASK_CAP = 50
SEND_POINTS = {"other_domain": 25, "chat_bot": 45, "paste_site": 45}

# brand words that are also everyday words: only these phrases count as "the page claims to be them"
GENERIC_BRAND_PHRASES = {
    "apple": ("apple id", "apple account", "apple support", "apple pay"),
    "amazon": ("amazon.com", "amazon prime", "amazon account", "amazon support"),
    "office": ("office 365", "microsoft office"), "outlook": ("outlook web", "outlook.com", "microsoft outlook"),
    "windows": ("windows defender", "windows security", "microsoft windows"), "regions": ("regions bank",),
    "spectrum": ("spectrum internet", "charter spectrum"), "chase": ("chase bank", "chase online", "jpmorgan chase"),
    "discover": ("discover card", "discover bank", "discover it"), "citi": ("citibank", "citi cards"),
}


# ====================================================================== small helpers
def _directory(deps: dict | None = None) -> list[dict]:
    fn = (deps or {}).get("scamwatch_directory")
    try:
        if fn is None:
            from . import identity                                     # noqa: PLC0415 - optional module
            fn = identity.directory
        return [e for e in (fn() or {}).get("entries") or [] if isinstance(e, dict)]
    except Exception:  # noqa: BLE001 - no directory: brands and household sites still work
        return []


def _host_of(site: str) -> str:
    s = (site or "").strip().lower()
    if not s:
        return ""
    if "://" not in s:
        s = "http://" + s
    return (urlsplit(s).hostname or "").strip(".")


def _reg(host: str) -> str:
    return registered_domain(host) if host else ""


def _site_key(host: str) -> str:
    """What gets blocked: the registered domain, or the full host on a shared-hosting domain."""
    reg = _reg(host)
    return host if reg in SHARED_HOSTING else reg


def _suffix_tld(host: str) -> tuple[str, str, str]:
    sub, dom, suffix = split_domain(host)
    return dom, suffix, (suffix.split(".")[-1] if suffix else "")


def _user_content(host: str) -> bool:
    return any(host == h or host.endswith("." + h) for h in USER_CONTENT)


def _ts(v: Any) -> int | None:
    s = str(v or "").strip()
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return int(d.timestamp())


def _salvage_json(text: str) -> Any:
    """A crt.sh answer cut off at the size cap: keep the complete rows."""
    cut = text.rfind("},")
    if cut <= 0 or not text.lstrip().startswith("["):
        return None
    try:
        return json.loads(text[:cut + 1] + "]")
    except ValueError:
        return None


def _join(words: list[str]) -> str:
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + " and " + words[-1]


# ====================================================================== what a page asks for (DOM, rules only)
class _PageParser(HTMLParser):
    """Collects forms and their fields (with label / nearby text), the title, site name and logo hints."""
    SKIP_TYPES = {"hidden", "submit", "button", "reset", "image", "checkbox", "radio", "range", "color"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.forms: list[dict] = []
        self.loose = {"action": None, "fields": [], "loose": True}
        self.title, self.site_name, self.logos, self.icons, self.h1 = "", "", [], [], []
        self._form: dict | None = None
        self._labels: list[dict] = []
        self._labels_for: dict[str, str] = {}
        self._recent = ""
        self._skip = 0
        self._in_title = self._in_h1 = False
        self._n = 0

    def handle_starttag(self, tag, attrs):
        a = {str(k).lower(): str(v or "") for k, v in attrs}
        if tag in ("script", "style", "noscript", "template"):
            self._skip += 1
        elif tag == "form":
            self._form = {"action": a.get("action"), "fields": [], "loose": False}
            self.forms.append(self._form)
            self._recent = ""
        elif tag == "label":
            self._labels.append({"for": a.get("for", ""), "text": [], "fields": []})
        elif tag in ("input", "select", "textarea"):
            self._field(tag, a)
        elif tag == "title":
            self._in_title = True
        elif tag == "h1":
            self._in_h1 = True
        elif tag == "meta":
            key = (a.get("property") or a.get("name") or "").lower()
            if key in ("og:site_name", "application-name", "og:title") and a.get("content"):
                self.site_name = (self.site_name + " " + a["content"]).strip()[:200]
        elif tag == "img":
            # only images marked as a logo: payment badges and "sign in with" buttons name other brands
            blob = " ".join((a.get("alt", ""), a.get("title", ""), a.get("src", "").rsplit("/", 1)[-1],
                             a.get("class", ""), a.get("id", "")))
            if "logo" in blob.lower():
                self.logos.append(blob[:200])
        elif tag == "link" and "icon" in a.get("rel", "").lower():
            self.icons.append(a.get("href", "").rsplit("/", 1)[-1][:120])

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "template"):
            self._skip = max(0, self._skip - 1)
        elif tag == "form":
            self._form = None
        elif tag == "label" and self._labels:
            lab = self._labels.pop()
            text = " ".join(lab["text"]).strip()[:160]
            for f in lab["fields"]:
                f["label"] = (f["label"] + " " + text).strip()
            if lab["for"]:
                self._labels_for[lab["for"]] = text
        elif tag == "title":
            self._in_title = False
        elif tag == "h1":
            self._in_h1 = False

    def handle_data(self, data):
        if self._skip:
            return
        t = " ".join(data.split())
        if not t:
            return
        if self._in_title:
            self.title = (self.title + " " + t).strip()[:200]
        if self._in_h1:
            self.h1.append(t[:120])
        if self._labels:
            self._labels[-1]["text"].append(t)
        self._recent = (self._recent + " " + t)[-200:]

    def _field(self, tag: str, a: dict):
        typ = (a.get("type") or "text").lower() if tag == "input" else tag
        if typ in self.SKIP_TYPES or self._n >= MAX_FIELDS:
            return
        self._n += 1
        f = {"type": typ, "name": a.get("name", ""), "id": a.get("id", ""), "placeholder": a.get("placeholder", ""),
             "aria": a.get("aria-label", ""), "autocomplete": a.get("autocomplete", "").lower(),
             "title": a.get("title", ""), "accept": a.get("accept", "").lower(), "capture": "capture" in a,
             "near": self._recent[-120:], "label": ""}
        if self._labels:
            self._labels[-1]["fields"].append(f)
        (self._form or self.loose)["fields"].append(f)
        self._recent = ""

    def finish(self) -> None:
        for form in self.forms + [self.loose]:
            for f in form["fields"]:
                if not f["label"] and f["id"] in self._labels_for:
                    f["label"] = self._labels_for[f["id"]]


def _words(s: str) -> str:
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", s or "")
    return " " + re.sub(r"[^a-z0-9#]+", " ", s.lower()).strip() + " "


_P = {
    "gift_card": re.compile(r"gift ?card|giftcard|claim code|redemption code|redeem code|itunes code|steam code|"
                            r"google play code"),
    "cvv": re.compile(r" cvv2? | cvc2? | csc | cid | card code | card verification|cc csc| cvn "),
    "card": re.compile(r"card ?(number|num|no) |cardnumber|ccnumber| cc ?(number|num|no) |credit ?card|debit ?card|"
                       r" pan |cc number|cc exp| card exp|expiry|expiration"),
    "ssn": re.compile(r" ssn | social ?security|socsec| ss ?(#|no|num|number) | itin "),
    "otp": re.compile(r" otp |one ?time|verification ?code|verify ?code|sms ?code|text ?code|auth(entication)? ?code|"
                      r" 2fa | two ?factor| mfa |passcode|6 ?digit|confirmation code|access code"),
    "dob": re.compile(r" dob |date ?of ?birth|birth ?date|birthdate|birthday| bday | birth "),
    "password": re.compile(r"pass ?word|passwd| pwd | pin "),
    "security_code": re.compile(r"security ?code"),
    "id_hint": re.compile(r" id | licen[cs]e|passport|selfie|identity|identification|document|front|back|photo| dl "),
}


def classify_field(f: dict) -> str | None:
    """One of ssn, card, cvv, otp, gift_card, password, dob, id_photo — or 'security_code' (decided per form) / None."""
    ac = f.get("autocomplete", "")
    if f.get("type") == "file":
        hint = _words(" ".join((f.get("name", ""), f.get("id", ""), f.get("label", ""), f.get("near", ""),
                                f.get("aria", ""), f.get("title", ""))))
        if _P["id_hint"].search(hint) or "image" in f.get("accept", "") or f.get("capture"):
            return "id_photo"
        return None
    if ac.startswith("cc-csc"):
        return "cvv"
    if ac.startswith(("cc-number", "cc-exp")):
        return "card"
    if ac == "one-time-code":
        return "otp"
    if ac.startswith("bday"):
        return "dob"
    own = _words(" ".join((f.get("name", ""), f.get("id", ""), f.get("placeholder", ""), f.get("aria", ""),
                           f.get("title", ""), f.get("label", ""))))
    for text in (own, _words(f.get("near", ""))):
        for kind in ("gift_card", "cvv", "card", "ssn", "otp", "dob"):
            if _P[kind].search(text):
                return kind
        if _P["security_code"].search(text):
            return "security_code"
        if _P["password"].search(text):
            return "password"
        if text is own and f.get("type") == "password":
            return "password"
    if ac in ("current-password", "new-password") or f.get("type") == "password":
        return "password"
    return None


def _dest(action: str | None, page_host: str) -> tuple[str | None, str | None]:
    a = (action or "").strip()
    if not a or a.startswith("#"):
        return page_host, "same_site"
    low = a.lower()
    if low.startswith(("javascript:", "data:", "about:")):
        return None, None
    if low.startswith("mailto:"):
        host = a[7:].split("?", 1)[0].rsplit("@", 1)[-1].strip().lower()
    else:
        host = (urlsplit(urljoin(f"https://{page_host}/", a)).hostname or "").lower()
    if not host:
        return None, None
    return host, host_kind(host, page_host)


def host_kind(host: str, page_host: str) -> str:
    reg = _reg(host)
    if host in CHAT_BOT_HOSTS or reg in {"discord.com", "discordapp.com"}:
        return "chat_bot"
    if host in PASTE_SITES or reg in PASTE_SITES:
        return "paste_site"
    if _site_key(host) == _site_key(page_host) or host == page_host:
        return "same_site"
    return "other_domain"


def analyze_dom(dom: str, page_host: str) -> dict:
    """-> {asks: [kind], forms: [{dest_host, dest_kind, kinds}], sends_to, title, site_name, logos, h1}. Rules only."""
    p = _PageParser()
    try:
        p.feed((dom or "")[:MAX_DOM])
        p.close()
    except Exception:  # noqa: BLE001 - a broken page still gives whatever was read before the break
        pass
    p.finish()
    asks: set[str] = set()
    sends: dict[tuple, set] = {}
    loose_kinds: set[str] = set()
    for form in p.forms + [p.loose]:
        raw = [classify_field(f) for f in form["fields"]]
        has_card = "card" in raw or "cvv" in raw
        kinds = {("cvv" if has_card else "otp") if k == "security_code" else k for k in raw if k}
        if not kinds:
            continue
        asks |= kinds
        if form.get("loose"):
            loose_kinds |= kinds
            continue
        host, kind = _dest(form.get("action"), page_host)
        if host:
            sends.setdefault((host, kind), set()).update(kinds)
        else:
            loose_kinds |= kinds
    for m in CHAT_BOT_IN_SCRIPT.finditer(dom or ""):              # a page script posting to a chat bot
        host = (m.group(1) or m.group(2) or m.group(3) or "").lower()
        if host and asks and (host, "chat_bot") not in sends:
            sends[(host, "chat_bot")] = set(loose_kinds or asks)
    order = {"chat_bot": 0, "paste_site": 1, "other_domain": 2, "same_site": 3}
    sends_to = [{"host": h, "kind": k, "carries": [x for x in ASK_ORDER if x in c]}
                for (h, k), c in sorted(sends.items(), key=lambda kv: (order.get(kv[0][1], 9), kv[0][0]))]
    return {"asks": [k for k in ASK_ORDER if k in asks], "sends_to": sends_to[:10], "title": p.title,
            "site_name": p.site_name, "logos": p.logos[:1] + p.icons[:1], "h1": p.h1[:2]}   # the page's own logo first


# ====================================================================== brands versus the real domain
def _brand_catalog(deps: dict | None = None) -> list[dict]:
    out = []
    for key, sites in heuristics.BRANDS.items():
        phrases = GENERIC_BRAND_PHRASES.get(key)
        nice = st._nice(key).lower()
        pats = list(phrases) if phrases else [key] + ([nice] if nice != key else [])
        out.append({"key": key, "name": st._nice(key), "sites": set(sites), "phrases": pats})
    for e in _directory(deps):
        site = _reg(_host_of(e.get("site", "")))
        if not site:
            continue
        key = re.sub(r"[^a-z0-9]", "", str(e.get("name", "")).lower())
        if key in GENERIC_BRAND_PHRASES:
            continue
        names = [str(e.get("name", "")).lower()] + [str(x).lower() for x in e.get("aliases") or []
                                                    if len(str(x)) >= 4 and not str(x).lower().startswith("the ")]
        names = [n for n in names if n and n.split()[0] not in GENERIC_BRAND_PHRASES]
        if names:
            out.append({"key": e.get("id") or key, "name": e.get("name") or site, "sites": {site}, "phrases": names})
    return out


def _phrase_in(phrase: str, text: str) -> bool:
    return bool(re.search(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])", text))


def brand_vs_domain(page_host: str, scan_brands: list[str], parsed: dict, deps: dict | None = None) -> dict | None:
    """The brand the page shows (urlscan's brand verdict, the title / site name / logo) versus its real domain."""
    page_reg = _reg(page_host)
    cat = _brand_catalog(deps)
    found, seen_in = None, None
    for b in scan_brands or []:
        k = re.sub(r"[^a-z0-9]", "", str(b).lower())
        hit = next((c for c in cat if c["key"] == k or re.sub(r"[^a-z0-9]", "", c["name"].lower()) == k), None)
        if hit:
            found, seen_in = hit, "scan"
            break
    if found is None:
        for where, text in (("title", " ".join([parsed.get("title", ""), parsed.get("site_name", "")] + parsed.get("h1", []))),
                            ("logo", " ".join(parsed.get("logos", [])))):
            low = " " + re.sub(r"[_\-]+", " ", (text or "").lower()) + " "
            found = next((c for c in cat if any(_phrase_in(ph, low) for ph in c["phrases"])), None)
            if found:
                seen_in = where
                break
    if found is None:
        return None
    matches = (not _user_content(page_host)) and (
        page_reg in found["sites"] or any(page_host == s or page_host.endswith("." + s) for s in found["sites"])
        or (found["key"] in heuristics.BRANDS and st.is_official(found["key"], page_host)))
    return {"brand": found["name"], "official_sites": sorted(found["sites"])[:5], "page_domain": page_reg,
            "matches": bool(matches), "seen_in": seen_in}


# ====================================================================== the verdict
def assess(url: str, page_host: str, parsed: dict | None, scan: dict | None, age_days: int | None,
           lookalike: dict | None = None, deps: dict | None = None) -> dict:
    """Pure rules. Strong: the question itself, brand on the wrong domain, data sent off-site. Moderate: new domain."""
    parsed = parsed or {"asks": [], "sends_to": [], "title": "", "site_name": "", "logos": [], "h1": []}
    scan = scan or {}
    score, reasons = 0, []
    asks = parsed["asks"]
    labels = [ASK_LABELS[k] for k in asks]
    if asks:
        pts = min(ASK_CAP, sum(ASK_POINTS[k] for k in asks))
        score += pts
        strong = [ASK_LABELS[k] for k in asks if k in STRONG_ASKS]
        if strong:
            reasons.append(f"It asks for your {_join(strong)}: a real company almost never needs this on a web page")
        else:
            reasons.append(f"It asks for your {_join(labels)}")
    offsite = [s for s in parsed["sends_to"] if s["kind"] != "same_site"]
    send_kind = None
    for kind in ("chat_bot", "paste_site", "other_domain"):
        hits = [s for s in offsite if s["kind"] == kind]
        if hits:
            send_kind = send_kind or kind
            score += SEND_POINTS[kind]
            h = hits[0]["host"]
            reasons.append({"chat_bot": f"What you type goes to a chat-app robot ({h}), not to a company",
                            "paste_site": f"What you type is posted to a public paste site ({h})",
                            "other_domain": f"What you type is sent to a different website ({h})"}[kind])
    bvd = brand_vs_domain(page_host, list(scan.get("brands") or []), parsed, deps)
    if bvd and not bvd["matches"]:
        score += 35 if bvd["seen_in"] == "title" else 40
        reasons.append(f"It shows the {bvd['brand']} name, but it isn't on {bvd['brand']}'s real website "
                       f"({', '.join(bvd['official_sites'][:2])})")
    if age_days is not None:
        if age_days < 14:
            score += 20
            reasons.append(f"This web address is brand new: {age_days} day{'s' if age_days != 1 else ''} old")
        elif age_days < 60:
            score += 10
            reasons.append(f"This web address is only {age_days} days old")
    a = heuristics.analyze_hostname(page_host)
    if a.category in BRAND_CATS and a.score >= 30 and not (bvd and not bvd["matches"]):
        score += min(30, a.score)
        reasons.append(a.reasons[0])
    if lookalike:
        score += 40
        reasons.append(f"Guardian found this address copying {lookalike['looks_like']} and blocks it at home")
    if scan.get("malicious"):
        score += 40
        reasons.append("urlscan.io's scanners say this page is harmful")
    elif int(scan.get("score") or 0) > 0:
        score += 10
        reasons.append("urlscan.io found something odd about this page")
    score = max(0, min(100, score))
    level = checker_mod.level(score)
    # one plain sentence
    if asks:
        shown = labels if len(labels) <= 3 else labels[:3] + ["other private details"]
        verdict = f"This page asks for your {_join(shown)}"
        verdict += {"chat_bot": " and sends it to a chat-app robot, not to a company.",
                    "paste_site": " and posts it on a public paste site.",
                    "other_domain": " and sends it to another website."}.get(send_kind or "", ".")
        if bvd and not bvd["matches"]:
            verdict += f" It uses the {bvd['brand']} name, but it isn't {bvd['brand']}'s real website."
    elif bvd and not bvd["matches"]:
        verdict = f"This page uses the {bvd['brand']} name, but it isn't {bvd['brand']}'s real website."
    elif level != "looks_ok" and reasons:
        verdict = f"This page has signs of a scam: {reasons[0][0].lower() + reasons[0][1:]}."
    else:
        verdict = "Guardian didn't find anything on this page asking for private details."
    advice = {"scam_likely": "Don't type anything into this page. Close it, and delete the message it came in. You can "
                             "report it with the links below.",
              "caution": "Don't enter private details here. If it claims to be a company you use, go to their real "
                         "website or app yourself instead.",
              "looks_ok": "Nothing alarming was found, but a clean check isn't a guarantee. Never enter a code or your "
                          "Social Security number on a page you reached from a message."}[level]
    return {"asks": [{"kind": k, "label": ASK_LABELS[k], "strong": k in STRONG_ASKS} for k in asks],
            "sends_to": parsed["sends_to"], "brand_vs_domain": bvd, "verdict": verdict, "level": level,
            "score": score, "reasons": reasons, "advice": advice,
            "category": ("credential_harvest" if asks else "impersonation") if level != "looks_ok" else None}


def parse_rdap(d: dict, now: float) -> dict:
    out: dict[str, Any] = {"registered_days": None, "registrar": None, "abuse_email": None, "registrar_url": None}
    for ev in d.get("events") or []:
        if isinstance(ev, dict) and ev.get("eventAction") == "registration":
            t = _ts(ev.get("eventDate"))
            if t is not None:
                out["registered_days"] = max(0, int((now - t) // DAY))
            break

    def vcard(ent: dict, field: str) -> str | None:
        arr = ent.get("vcardArray")
        if isinstance(arr, list) and len(arr) > 1 and isinstance(arr[1], list):
            for item in arr[1]:
                if isinstance(item, list) and len(item) >= 4 and item[0] == field and isinstance(item[3], str):
                    return item[3].strip() or None
        return None

    for ent in d.get("entities") or []:
        if not isinstance(ent, dict) or "registrar" not in (ent.get("roles") or []):
            continue
        out["registrar"] = (vcard(ent, "fn") or "")[:80] or None
        for link in ent.get("links") or []:
            href = str((link or {}).get("href") or "")
            if href.startswith("https://") and "rdap" not in href:
                out["registrar_url"] = href[:200]
                break
        for sub in ent.get("entities") or []:
            if isinstance(sub, dict) and "abuse" in (sub.get("roles") or []):
                email = vcard(sub, "email")
                if email and re.fullmatch(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", email):
                    out["abuse_email"] = email.lower()
        break
    return out


def report_links(url: str, reg: str, rd: dict | None) -> list[dict]:
    note = "Guardian doesn't send this for you: you open it, check it and press send yourself."
    links = [{"kind": "google_safe_browsing", "label": "Report it to Google Safe Browsing",
              "url": GSB_REPORT.format(url=quote(url, safe="")), "paste": url, "note": note},
             {"kind": "netcraft", "label": "Report it to Netcraft (paste the link into their form)",
              "url": NETCRAFT_REPORT, "paste": url, "note": note}]
    rd = rd or {}
    who = rd.get("registrar") or "the company that sold this web address"
    if rd.get("abuse_email"):
        subject = quote(f"Phishing website: {reg}")
        body = quote(f"Hello,\n\nThis website is being used for a scam: {url}\nPlease investigate and suspend it.\n")
        links.append({"kind": "registrar", "label": f"Tell {who} (the abuse team for {reg})",
                      "url": f"mailto:{rd['abuse_email']}?subject={subject}&body={body}", "note": note})
    elif rd.get("registrar_url"):
        links.append({"kind": "registrar", "label": f"Tell {who} (look for 'report abuse')",
                      "url": rd["registrar_url"], "paste": url, "note": note})
    else:
        links.append({"kind": "registrar", "label": "Find who sold this web address (ICANN lookup) to report it",
                      "url": ICANN_LOOKUP.format(domain=quote(reg)), "paste": url, "note": note})
    return links


# ====================================================================== spelling permutations
HOMO_SWAPS = [("o", "0"), ("l", "1"), ("i", "1"), ("i", "l"), ("l", "i"), ("e", "3"), ("a", "4"), ("s", "5"),
              ("m", "rn"), ("w", "vv"), ("rn", "m"), ("g", "q"), ("b", "d"), ("d", "b"), ("u", "v")]


def permutations(domain: str) -> list[str]:
    """Spelling changes that do NOT contain the real name (those are found by the CT name search)."""
    dom, suffix, tld = _suffix_tld(domain)
    if len(dom) < MIN_PERM_LABEL or not suffix:
        return []
    cands: list[str] = []
    for i in range(len(dom)):                                          # omission
        cands.append(dom[:i] + dom[i + 1:])
    for i in range(len(dom) - 1):                                      # transposition
        if dom[i] != dom[i + 1]:
            cands.append(dom[:i] + dom[i + 1] + dom[i] + dom[i + 2:])
    for a, b in HOMO_SWAPS:                                            # look-alike letters, one at a time
        start = dom.find(a)
        while start != -1:
            cands.append(dom[:start] + b + dom[start + len(a):])
            start = dom.find(a, start + 1)
    for i in range(1, len(dom)):                                       # hyphenation
        if dom[i - 1] != "-" and dom[i] != "-":
            cands.append(dom[:i] + "-" + dom[i:])
    suffixes = ["com", "org", "us"] if tld in NEVER_BLOCK_TLDS else ([suffix] + (["com"] if suffix != "com" else []))
    out, seen = [], set()
    for c in cands:
        c = c.strip("-")
        if len(c) < 3 or c == dom or dom in c or not re.fullmatch(r"[a-z0-9-]+", c):
            continue
        for s in suffixes:
            d = f"{c}.{s}"
            if d not in seen:
                seen.add(d)
                out.append(d)
    return out


def _lookalike_reason(host: str, label: str, site: str) -> str | None:
    """Is this certificate name a lookalike of `site` (whose name is `label`)?"""
    if label in heuristics.BRANDS:
        a = heuristics.analyze_hostname(host)
        if a.category in BRAND_CATS and a.score >= 40:
            return a.reasons[0]
    sub, dom, _ = split_domain(host)
    tokens = [t for t in heuristics.TOKEN_SPLIT.split(f"{sub}.{dom}") if t]
    lures = heuristics.LURE_WORDS | EXTRA_LURES
    for t in tokens:
        if t == label:
            if any(x in lures for x in tokens if x != label) or any(x in ("com", "gov", "org", "net") for x in tokens):
                return f"Uses the name '{label}' with words like 'login' or 'secure' on an address that isn't {site}"
        elif (t.startswith(label) and t[len(label):] in lures) or (t.endswith(label) and t[:-len(label)] in lures):
            return f"Uses the name '{label}' with words like 'login' or 'secure' on an address that isn't {site}"
    return None


# ====================================================================== the service
class ScamWatch:
    def __init__(self, store, deps: dict):
        self.store, self.deps = store, deps
        store.ensure(SCHEMA)
        self.transport = deps.get("scamwatch_transport") or deps.get("shield_transport")
        self.now = deps.get("scamwatch_now") or time.time
        self.pace = float(deps.get("scamwatch_pace", 1.5))
        self.ct_per_run = int(deps.get("scamwatch_ct_per_run") or CT_PER_RUN)
        self._rdap_cache: dict[str, tuple[float, dict]] = {}
        self._rdap_bucket = st.Bucket(RDAP_PER_HOUR, 3600, self.now)
        self._task: asyncio.Task | None = None
        self._running = asyncio.Lock()
        self._dir_sites: set[str] | None = None

    # ---- protected names
    def _directory_sites(self) -> set[str]:
        if self._dir_sites is None:                                    # the directory file is fixed per release
            self._dir_sites = {_reg(_host_of(e.get("site", ""))) for e in _directory(self.deps)} - {""}
        return self._dir_sites

    def household_sites(self) -> list[str]:
        return [r["domain"] for r in self.store.q("SELECT domain FROM scamwatch_watch ORDER BY added, domain")]

    def watched(self) -> list[tuple[str, str]]:
        """[(registered domain, source)] — household first, then the directory, then brands."""
        out: dict[str, str] = {}
        for d in self.household_sites():
            out.setdefault(d, "household")
        for d in sorted(self._directory_sites()):
            out.setdefault(d, "directory")
        for brand, doms in heuristics.BRANDS.items():
            for d in sorted(doms):
                if split_domain(d)[1] == brand:
                    out.setdefault(d, "brand")
        return list(out.items())

    def protected(self, key: str) -> bool:
        """Never blocked: official brand domains, the directory, the household's own sites, .gov/.mil/.edu."""
        key = (key or "").lower().strip(".")
        reg = _reg(key)
        dom, suffix, tld = _suffix_tld(key)
        if not reg or reg in heuristics.ALL_OFFICIAL or key in heuristics.ALL_OFFICIAL:
            return True
        if tld in NEVER_BLOCK_TLDS or suffix.endswith((".gov", ".mil", ".edu")):
            return True
        if reg in self._directory_sites() or reg in set(self.household_sites()):
            return True
        return dom in heuristics.BRANDS and st.is_official(dom, reg)

    def official_name(self, host: str) -> str | None:
        """The organisation whose real website this is, or None (user-content hosts never count)."""
        if _user_content(host):
            return None
        reg = _reg(host)
        for e in _directory(self.deps):
            if _reg(_host_of(e.get("site", ""))) == reg:
                return str(e.get("name") or reg)
        for brand, doms in heuristics.BRANDS.items():
            if reg in doms:
                return st._nice(brand)
        dom = split_domain(host)[1]
        if dom in heuristics.BRANDS and st.is_official(dom, host):
            return st._nice(dom)
        return None

    # ---- outbound (crt.sh, RDAP): never the suspicious site itself
    def _client(self, timeout: float, follow: bool = False) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self.transport, timeout=timeout, follow_redirects=follow,
                                 headers={"user-agent": USER_AGENT})

    async def crtsh(self, q: str) -> list[dict] | None:
        url = CRTSH.format(q=quote(q, safe=""))
        buf = bytearray()
        self.last_cut = False
        try:
            async with self._client(CT_TIMEOUT) as c:
                async with c.stream("GET", url) as r:
                    if r.status_code != 200:
                        return None
                    async for chunk in r.aiter_bytes():
                        buf += chunk
                        if len(buf) > CT_MAX_BYTES:
                            self.last_cut = True        # older rows may be missing: ages from this answer can't be trusted
                            break
        except httpx.HTTPError:
            return None
        text = buf.decode("utf-8", "replace").strip()
        if not text:
            return []
        try:
            data = json.loads(text)
        except ValueError:
            data = _salvage_json(text)
        return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else None

    async def rdap(self, reg: str) -> dict:
        hit = self._rdap_cache.get(reg)
        if hit and hit[0] > self.now():
            return hit[1]
        empty = {"registered_days": None, "registrar": None, "abuse_email": None, "registrar_url": None}
        if not reg or not self._rdap_bucket.take():
            return empty
        try:
            async with self._client(4.0, follow=True) as c:
                r = await c.get(RDAP_URL.format(domain=quote(reg)), headers={"accept": "application/rdap+json"})
            if r.status_code != 200:
                return empty
            res = parse_rdap(r.json() or {}, self.now())
        except (httpx.HTTPError, ValueError, AttributeError):
            return empty
        self._rdap_cache[reg] = (self.now() + RDAP_TTL_S, res)
        if len(self._rdap_cache) > 5000:
            self._rdap_cache.clear()
        return res

    # ---- ledger + notify
    async def ledger(self, member: str, action: str, target: str, status: str, detail: str | None = None,
                     actor: str = "human") -> None:
        fn = self.deps.get("identity_ledger")
        if not fn:
            return
        try:
            await call(fn, member=member, actor=actor, action=action, target=target, status=status, presence=False,
                       detail=detail)
        except Exception:  # noqa: BLE001 - the ledger must never break the action itself
            log.exception("identity ledger write failed")

    async def _notify(self, message: str) -> None:
        fn = self.deps.get("notify")
        if not fn:
            return
        try:
            await call(fn, "home", "lookalike_blocked", message)
        except Exception:  # noqa: BLE001
            log.exception("scamwatch notify failed")

    # ================================================================== lookalike watch
    def _due(self, now: float) -> tuple[list[tuple[str, str, str]], list[tuple[str, str, str]]]:
        checked = {r["query"]: r["checked"] for r in self.store.q("SELECT query, checked FROM scamwatch_ct")}
        labels, perms, seen = [], [], set()
        for site, _src in self.watched():
            label = split_domain(site)[1]
            if len(label) >= MIN_CT_LABEL and label not in seen:
                seen.add(label)
                q = f"%{label}%"
                if checked.get(q, 0) < now - LABEL_RECHECK_S:
                    labels.append((q, label, site))
        for site, _src in self.watched():
            for d in permutations(site):
                if checked.get(d, 0) < now - PERM_RECHECK_S and not self.protected(d):
                    perms.append((d, split_domain(site)[1], site))
        labels.sort(key=lambda t: checked.get(t[0], 0))
        perms.sort(key=lambda t: checked.get(t[0], 0))
        return labels, perms

    @staticmethod
    def _cert_names(rows: list[dict]) -> dict[str, tuple[int | None, int | None, str]]:
        """key -> (first not_before, last not_before, an example name)."""
        out: dict[str, tuple[int | None, int | None, str]] = {}
        for row in rows:
            t = _ts(row.get("not_before")) or _ts(row.get("entry_timestamp"))
            names = (str(row.get("name_value") or "") + "\n" + str(row.get("common_name") or "")).split("\n")
            for n in names:
                n = n.strip().lower().removeprefix("*.").strip(".")
                if not n or "." not in n or not re.fullmatch(r"[a-z0-9.-]+", n):
                    continue
                key = _site_key(n)
                lo, hi, ex = out.get(key, (None, None, n))
                if t is not None:
                    lo = t if lo is None else min(lo, t)
                    hi = t if hi is None else max(hi, t)
                out[key] = (lo, hi, ex)
        return out

    def _known(self, key: str) -> bool:
        return bool(self.store.q("SELECT 1 FROM scamwatch_lookalikes WHERE domain=?", (key,)))

    async def _block(self, key: str, site: str, source: str, reason: str, first_cert: int | None,
                     now: float, watch_only: bool = False) -> bool:
        if self.protected(key) or self._known(key):
            return False
        gdb = None if watch_only else self.deps.get("guardian_db")
        oid, status, expires = None, "watching", None
        if gdb is not None:
            try:
                if hasattr(gdb, "override_for") and gdb.override_for([key], None) == "allow":
                    return False                                       # the admin already allowed it
                oid = gdb.add_override(key, "block", None, BLOCK_TTL_S)
                status, expires = "blocked", int(now + BLOCK_TTL_S)
            except Exception:  # noqa: BLE001
                log.exception("scamwatch: DNS block failed for %s", key)
        self.store.x("INSERT INTO scamwatch_lookalikes(domain,household,looks_like,source,reason,first_cert,found,status,"
                     "override_id,expires,notified,updated) VALUES(?,?,?,?,?,?,?,?,?,?,0,?)",
                     (key, "home", site, source, reason[:200], first_cert, int(now), status, oid, expires, int(now)))
        await self.ledger("admin", "lookalike_block", key, status,
                          f"looks like {site}; Guardian blocked it automatically" if status == "blocked"
                          else f"looks like {site}; DNS blocking isn't available", actor="ai")
        return True

    async def run(self, now: float | None = None) -> dict:
        """One look: CT name searches, then spelling permutations, inside the crt.sh budget."""
        async with self._running:
            now = float(now or self.now())
            labels, perms = self._due(now)
            budget = self.ct_per_run
            label_budget = (budget + 1) // 2
            queue = [("label", *t) for t in labels[:label_budget]]
            queue += [("perm", *t) for t in perms[:max(0, budget - len(queue))]]
            used = fails = 0
            new: list[str] = []
            for kind, q, label, site in queue:
                if fails >= CT_FAILS_STOP:
                    break
                if used and self.pace > 0:
                    await asyncio.sleep(self.pace)
                used += 1
                rows = await self.crtsh(q)
                if rows is None:
                    fails += 1
                    continue
                fails = 0
                hits = 0
                names = self._cert_names(rows)
                if kind == "label":
                    cut = getattr(self, "last_cut", False)
                    for key, (lo, _hi, ex) in names.items():
                        if lo is None or lo < now - NEW_DAYS * DAY or self.protected(key) or self._known(key):
                            continue
                        reason = _lookalike_reason(ex, label, site)
                        if not reason:
                            continue
                        watch_only = False
                        if cut:
                            # the answer was cut off, so this name may only look new: confirm its first certificate with
                            # an exact lookup, or just watch it when the budget or crt.sh doesn't allow that
                            exact = None
                            if used < budget:
                                used += 1
                                exact = await self.crtsh(key)
                            got = self._cert_names(exact or []).get(key) if exact is not None and not self.last_cut else None
                            if got is None or got[0] is None:
                                watch_only = True
                            elif got[0] < now - NEW_DAYS * DAY:
                                continue
                            else:
                                lo = got[0]
                        if await self._block(key, site, "ct", reason, lo, now, watch_only=watch_only):
                            if not watch_only:
                                new.append(key)
                            hits += 1
                else:
                    firsts = [lo for lo, _hi, _ex in names.values() if lo is not None]
                    if firsts and min(firsts) >= now - NEW_DAYS * DAY:
                        reason = f"Spelled like {site} with a small change ({q})"
                        if await self._block(q, site, "spelling", reason, min(firsts), now):
                            new.append(q)
                            hits += 1
                self.store.x("INSERT INTO scamwatch_ct(query,kind,checked,hits) VALUES(?,?,?,?) ON CONFLICT(query) "
                             "DO UPDATE SET checked=excluded.checked, hits=scamwatch_ct.hits+excluded.hits",
                             (q, kind, int(now), hits))
            await self._tell(new)
            self.store.x("INSERT INTO scamwatch_state(k,v) VALUES('last_run',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                         (str(int(now)),))
            return {"queries": used, "new_blocks": new, "failed": fails, "ran_at": int(now)}

    async def _tell(self, new: list[str]) -> None:
        """Tell the household once per new lookalike (a few per run; one line for the rest)."""
        rows = []
        for d in new:
            rows += self.store.q("SELECT * FROM scamwatch_lookalikes WHERE domain=? AND notified=0", (d,))
        for r in rows[:NOTIFY_PER_RUN]:
            done = "blocked it on your home network" if r["status"] == "blocked" else "added it to the watch list"
            await self._notify(f"Guardian found a new fake website made to look like {r['looks_like']} "
                               f"({r['domain']}) and {done}. If anyone sends you that link, don't open it.")
        if len(rows) > NOTIFY_PER_RUN:
            await self._notify(f"Guardian also blocked {len(rows) - NOTIFY_PER_RUN} more look-alike websites today. "
                               "The list is in Security Center.")
        for r in rows:
            self.store.x("UPDATE scamwatch_lookalikes SET notified=1 WHERE domain=?", (r["domain"],))

    def last_run(self) -> int | None:
        r = self.store.q("SELECT v FROM scamwatch_state WHERE k='last_run'")
        try:
            return int(r[0]["v"]) if r else None
        except (TypeError, ValueError):
            return None

    def lookalikes(self) -> dict:
        rows = self.store.q("SELECT * FROM scamwatch_lookalikes ORDER BY found DESC, domain LIMIT 500")
        last = self.last_run()
        return {"lookalikes": [{"domain": r["domain"], "looks_like": r["looks_like"], "source": r["source"],
                                "reason": r["reason"], "found": r["found"], "first_cert": r["first_cert"],
                                "status": r["status"], "expires": r["expires"]} for r in rows],
                "watching": {"sites": len(self.watched()), "household": self.household_sites()},
                "last_run": last, "next_run": (last + RUN_EVERY_S) if last else None}

    async def unblock(self, domain: str) -> dict:
        d = (domain or "").strip().lower().strip(".")
        rows = self.store.q("SELECT * FROM scamwatch_lookalikes WHERE domain=?", (d,))
        if not rows:
            raise HTTPException(404, "Guardian hasn't blocked that web address")
        r = rows[0]
        gdb = self.deps.get("guardian_db")
        if gdb is not None and r["override_id"]:
            try:
                gdb.delete_override(int(r["override_id"]))
            except Exception:  # noqa: BLE001
                log.exception("scamwatch: could not remove the DNS block for %s", d)
        self.store.x("UPDATE scamwatch_lookalikes SET status='unblocked', override_id=NULL, expires=NULL, updated=? "
                     "WHERE domain=?", (int(self.now()), d))
        await self.ledger("admin", "lookalike_unblock", d, "done", f"looked like {r['looks_like']}")
        return {"domain": d, "status": "unblocked"}

    async def set_watch(self, extra: list, replace: bool = False) -> dict:
        refused, good = [], []
        for raw in list(extra or [])[:100]:
            host = _host_of(str(raw))
            if not host or "." not in host or checker_mod._private_host("http://" + host):
                refused.append(f"{str(raw)[:60]}: not a web address")
                continue
            good.append(_reg(host))
        now = int(self.now())
        if replace:
            self.store.x("DELETE FROM scamwatch_watch")
        have = set(self.household_sites())
        for reg in dict.fromkeys(good):
            if reg in have:
                continue
            if len(have) >= 50:
                refused.append(f"{reg}: the watch list is full (50 sites)")
                continue
            self.store.x("INSERT OR IGNORE INTO scamwatch_watch(domain,household,added) VALUES(?,?,?)", (reg, "home", now))
            have.add(reg)
        await self.ledger("admin", "scamwatch_watch", ", ".join(sorted(have))[:120] or "(none)", "done",
                          f"{len(have)} household sites watched")
        return {"household": self.household_sites(), "watching": len(self.watched()), "refused": refused}

    # ---- background worker
    def start(self) -> None:
        if self._task is not None:
            return
        try:
            self._task = asyncio.get_running_loop().create_task(self._loop())
        except RuntimeError:
            self._task = None

    async def stop(self) -> None:
        t, self._task = self._task, None
        if t is not None:
            t.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t

    async def _loop(self) -> None:
        await asyncio.sleep(FIRST_RUN_DELAY_S)
        while True:
            try:
                last = self.last_run() or 0
                if self.now() - last >= RUN_EVERY_S - 60:
                    await self.run()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("scamwatch worker run failed")
            await asyncio.sleep(3600)

    # ================================================================== safe-look reports
    def _row(self, rid: str, member: str) -> dict:
        rows = self.store.q("SELECT * FROM scamwatch_reports WHERE id=? AND member=?", (rid, member))
        if not rows:
            raise HTTPException(404, "No such report")
        return dict(rows[0])

    def _save(self, rid: str, status: str, result: dict | None = None, polls: int | None = None) -> None:
        sets, args = ["status=?", "updated=?"], [status, int(self.now())]
        if result is not None:
            sets += ["result=?", "score=?", "level=?"]
            args += [json.dumps(result, separators=(",", ":")), int(result.get("score") or 0), result.get("level")]
        if polls is not None:
            sets.append("polls=?")
            args.append(polls)
        self.store.x(f"UPDATE scamwatch_reports SET {', '.join(sets)} WHERE id=?", (*args, rid))

    def view(self, row: dict) -> dict:
        base = {"id": row["id"], "status": row["status"], "url": row["url"], "host": row["host"],
                "created": row["created"]}
        if row["status"] == "pending":
            base.update({"poll": f"/api/f/scamwatch/report/{row['id']}",
                         "message": "urlscan.io is opening the page on its own computers, not yours. This takes about "
                                    "30 seconds."})
            return base
        base.update(json.loads(row["result"] or "{}"))
        return base

    def _lookalike_row(self, host: str) -> dict | None:
        rows = self.store.q("SELECT * FROM scamwatch_lookalikes WHERE domain IN (?,?) AND status='blocked'",
                            (_site_key(host), host))
        return dict(rows[0]) if rows else None

    async def _age(self, url: str, host: str) -> tuple[int | None, str | None, str | None, dict]:
        reg = _reg(host)
        rd = await self.rdap(reg)
        age, source, first_seen = rd.get("registered_days"), None, None
        if age is not None:
            source = "registration"
        else:
            try:
                from .. import rdap as core_rdap                      # noqa: PLC0415
                hit = core_rdap._cache.get(reg)
                if hit and hit[0] > time.time() and hit[1] is not None:
                    age, source = hit[1], "registration"
            except Exception:  # noqa: BLE001
                pass
        sh = self.deps.get("shield")
        if sh is not None:
            try:
                h = await sh.site_history(url)
                first_seen = h.get("first_seen")
                if age is None and h.get("days_online") is not None:
                    age, source = h["days_online"], "archive"
            except Exception:  # noqa: BLE001 - age is an extra
                pass
        return age, source, first_seen, rd

    async def _finish(self, row: dict, scan: dict | None, dom: str | None) -> dict:
        url, host = row["url"], row["host"]
        page_host = ((scan or {}).get("final_host") or host).lower()
        parsed = analyze_dom(dom, page_host) if dom else None
        age, source, first_seen, rd = await self._age(url, page_host)
        res = assess(url, page_host, parsed, scan, age, self._lookalike_row(page_host) or self._lookalike_row(host),
                     self.deps)
        res.update({"scanned": dom is not None, "official": False, "age_days": age, "age_source": source,
                    "first_seen": first_seen, "page_host": page_host,
                    "report_links": report_links(url, _reg(page_host), rd) if res["level"] != "looks_ok" else [],
                    "screenshot_url": (scan or {}).get("screenshot_url")})
        if scan is not None and dom is None:
            res["note"] = "Guardian couldn't read the page's forms this time, so the list of what it asks for may be incomplete."
        self._save(row["id"], "done", res)
        await self.ledger(row["member"], "scam_report", host, res["level"], res["verdict"])
        return res

    def _official_result(self, host: str, name: str) -> dict:
        reg = _reg(host)
        return {"scanned": False, "official": True, "asks": [], "sends_to": [],
                "brand_vs_domain": {"brand": name, "official_sites": [reg], "page_domain": reg, "matches": True,
                                    "seen_in": "address"},
                "age_days": None, "age_source": None, "first_seen": None, "verdict": f"This is {name}'s real website.",
                "level": "looks_ok", "score": 0, "reasons": [], "category": None,
                "advice": "It's still safest to go there by typing the address yourself or using the official app, "
                          "rather than tapping a link in a message.", "report_links": [], "screenshot_url": None}

    async def start_report(self, member: str, household: str, raw_url: str) -> tuple[int, dict]:
        url = st.public_url(raw_url)                                    # ValueError -> 400
        host = (urlsplit(url).hostname or "").lower()
        now = int(self.now())
        rid = secrets.token_urlsafe(12)

        def insert(status: str, scan_id: str | None = None) -> dict:
            self.store.x("INSERT INTO scamwatch_reports(id,member,household,created,updated,url,host,scan_id,status) "
                         "VALUES(?,?,?,?,?,?,?,?,?)", (rid, member, household, now, now, url, host, scan_id, status))
            return dict(self.store.q("SELECT * FROM scamwatch_reports WHERE id=?", (rid,))[0])

        name = self.official_name(host)
        if name:
            row = insert("pending")
            res = self._official_result(host, name)
            self._save(rid, "done", res)
            await self.ledger(member, "scam_report", host, "official", res["verdict"])
            return 200, self.view(dict(self.store.q("SELECT * FROM scamwatch_reports WHERE id=?", (rid,))[0]))
        mine = self.store.q("SELECT * FROM scamwatch_reports WHERE member=? AND url=? AND status='pending' AND created>=? "
                            "ORDER BY created DESC LIMIT 1", (member, url, now - PENDING_GIVE_UP_S))
        if mine:
            return 202, self.view(dict(mine[0]))
        recent = self.store.q("SELECT * FROM scamwatch_reports WHERE household=? AND url=? AND status='done' AND "
                              "created>=? AND result IS NOT NULL ORDER BY created DESC LIMIT 1",
                              (household, url, now - REPORT_REUSE_S))
        if recent:
            row = insert("pending")
            res = json.loads(recent[0]["result"])
            self._save(rid, "done", res)
            await self.ledger(member, "scam_report", host, res.get("level") or "done", res.get("verdict"))
            return 200, self.view(dict(self.store.q("SELECT * FROM scamwatch_reports WHERE id=?", (rid,))[0]))
        n = self.store.q("SELECT COUNT(*) n FROM scamwatch_reports WHERE member=? AND created>=?", (member, now - DAY))
        if int(n[0]["n"] or 0) >= REPORTS_PER_DAY:
            raise HTTPException(429, "That's a lot of safe looks today. Try again tomorrow, or ask the family.")
        sh = self.deps.get("shield")
        if sh is None or not sh.key("URLSCAN_KEY"):
            row = insert("pending")
            res = await self._finish(row, None, None)
            res["note"] = ("Guardian checked the web address only. To look inside pages safely, the owner adds a "
                           "urlscan.io key in Quick setup.")
            self._save(rid, "done", res)
            return 200, self.view(dict(self.store.q("SELECT * FROM scamwatch_reports WHERE id=?", (rid,))[0]))
        sub = await sh.lookat_submit(member, url)                       # ProviderError -> its status
        row = insert("pending", sub["scan_id"])
        await self.ledger(member, "scam_report", host, "started", "safe look on urlscan.io (unlisted)")
        return 202, self.view(row)

    async def get_report(self, member: str, rid: str) -> dict:
        row = self._row(rid, member)
        if row["status"] == "pending":
            await self._advance(row)
            row = self._row(rid, member)
        return self.view(row)

    async def _advance(self, row: dict) -> None:
        sh = self.deps.get("shield")
        if sh is None or not row["scan_id"]:
            await self._fail(row)
            return
        if self.now() - row["created"] > PENDING_GIVE_UP_S:
            await self._fail(row)
            return
        try:
            try:
                res = await sh.lookat_result(row["member"], row["scan_id"])
            except st.ProviderError as e:
                if e.status != 404:
                    raise
                sh._scans[row["scan_id"]] = (row["member"], sh.now())   # Guardian restarted since the scan began
                res = await sh.lookat_result(row["member"], row["scan_id"])
        except st.ProviderError:
            await self._fail(row)
            return
        if res.get("status") == "pending":
            return
        if res.get("status") != "done":
            await self._fail(row)
            return
        dom = await self._dom(sh, row["scan_id"])
        if dom is None and int(row["polls"] or 0) + 1 < DOM_TRIES:
            self._save(row["id"], "pending", polls=int(row["polls"] or 0) + 1)
            return
        await self._finish(row, res, dom)

    async def _dom(self, sh, uuid: str) -> str | None:
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", uuid or ""):
            return None
        try:
            r = await sh._req("GET", URLSCAN_DOM.format(uuid=uuid), timeout=8.0,
                              headers={"API-Key": sh.key("URLSCAN_KEY")})
        except httpx.HTTPError:
            return None
        if r.status_code != 200:
            return None
        return r.text[:MAX_DOM]

    async def _fail(self, row: dict) -> None:
        url, host = row["url"], row["host"]
        rd = await self.rdap(_reg(host))
        res = {"scanned": False, "official": False, "asks": [], "sends_to": [], "brand_vs_domain": None,
               "age_days": rd.get("registered_days"), "age_source": "registration" if rd.get("registered_days") is not None else None,
               "first_seen": None, "verdict": "The safe look didn't finish, so Guardian couldn't see what this page asks for.",
               "level": "caution", "score": 0, "reasons": [], "category": None,
               "advice": "Treat the link with care: don't enter anything on it. You can try the safe look again later.",
               "report_links": report_links(url, _reg(host), rd), "screenshot_url": None}
        self._save(row["id"], "failed", res)
        await self.ledger(row["member"], "scam_report", host, "failed", None)

    # ================================================================== link checker signal (raise-only)
    async def link_signal(self, url: str) -> dict | None:
        try:
            host = (urlsplit(st.public_url(url)).hostname or "").lower()
        except ValueError:
            return None
        if self.official_name(host):
            return None
        la = self._lookalike_row(host)
        if la:
            return {"score": SIGNAL_CAP, "category": "impersonation",
                    "reasons": [f"This web address is a fake copy of {la['looks_like']}: Guardian blocks it at home"],
                    "extra": {"scamwatch": {"lookalike_of": la["looks_like"]}}}
        rows = self.store.q("SELECT result, score, level FROM scamwatch_reports WHERE host=? AND status='done' AND "
                            "created>=? AND level IN ('caution','scam_likely') ORDER BY created DESC LIMIT 1",
                            (host, int(self.now()) - SIGNAL_DAYS * DAY))
        if not rows:
            return None
        try:
            res = json.loads(rows[0]["result"] or "{}")
        except ValueError:
            return None
        pts = max(0, min(SIGNAL_CAP, int(rows[0]["score"] or 0)))
        if not pts:
            return None
        return {"score": pts, "category": res.get("category") or "impersonation",
                "reasons": [f"A safe look at this page found: {res.get('verdict')}"] if res.get("verdict") else [],
                "extra": {"scamwatch": {"level": rows[0]["level"], "asks": [a["kind"] for a in res.get("asks") or []]}}}


# ====================================================================== family dashboard (counts only)
def summary(store, household: str) -> dict:
    try:
        la = store.q("SELECT SUM(CASE WHEN status='blocked' THEN 1 ELSE 0 END) b, "
                     "SUM(CASE WHEN status='unblocked' THEN 1 ELSE 0 END) u, COUNT(*) n FROM scamwatch_lookalikes")[0]
        since = int(time.time()) - 30 * DAY
        rp = store.q("SELECT COUNT(*) n, SUM(CASE WHEN level='scam_likely' THEN 1 ELSE 0 END) s, "
                     "SUM(CASE WHEN level='caution' THEN 1 ELSE 0 END) c FROM scamwatch_reports "
                     "WHERE household=? AND created>=?", (household, since))[0]
        w = store.q("SELECT COUNT(*) n FROM scamwatch_watch")[0]
        return {"lookalikes_blocked": int(la["b"] or 0), "lookalikes_unblocked": int(la["u"] or 0),
                "lookalikes_found": int(la["n"] or 0), "reports_30d": int(rp["n"] or 0),
                "reports_scam_likely_30d": int(rp["s"] or 0), "reports_caution_30d": int(rp["c"] or 0),
                "household_sites_watched": int(w["n"] or 0)}
    except Exception:  # noqa: BLE001
        return {"lookalikes_blocked": 0, "lookalikes_unblocked": 0, "lookalikes_found": 0, "reports_30d": 0,
                "reports_scam_likely_30d": 0, "reports_caution_30d": 0, "household_sites_watched": 0}


# ====================================================================== routes
def mount(r, deps: dict) -> ScamWatch:
    store, device_auth, require_auth = deps["store"], deps["device_auth"], deps["require_auth"]
    sw = ScamWatch(store, deps)
    deps["scamwatch"] = sw
    either = device_or_admin(device_auth, require_auth)
    chk = deps.get("checker")
    if chk is not None and hasattr(chk, "link_signals"):
        chk.link_signals.append(sw.link_signal)

    @r.post("/api/f/scamwatch/report")
    async def report(body: dict = Body(...), device: str = Depends(device_auth)):
        try:
            code, out = await sw.start_report(device, household_for(deps, device), str(body.get("url") or ""))
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except st.ProviderError as e:
            return JSONResponse({"message": e.message, "detail": e.message}, status_code=e.status)
        try:
            store.log_check(device, "scamwatch_report", {"score": out.get("score", 0), "level": out.get("level"),
                                                         "category": out.get("category")})
        except Exception:  # noqa: BLE001
            pass
        out.pop("category", None)
        return JSONResponse(out, status_code=code)

    @r.get("/api/f/scamwatch/report/{rid}")
    async def report_get(rid: str, device: str = Depends(device_auth)):
        out = await sw.get_report(device, rid[:40])
        out.pop("category", None)
        return out

    @r.get("/api/f/scamwatch/lookalikes")
    async def lookalikes(_: str | None = Depends(either)):
        return sw.lookalikes()

    @r.post("/api/admin/scamwatch/lookalikes/{domain}/unblock")
    async def unblock(domain: str, _: Any = Depends(require_auth)):
        return await sw.unblock(domain[:253])

    @r.post("/api/admin/scamwatch/watch")
    async def watch(body: dict = Body(...), _: Any = Depends(require_auth)):
        extra = body.get("extra_domains")
        if not isinstance(extra, list):
            raise HTTPException(400, "Send extra_domains: a list of the household's own websites")
        return await sw.set_watch(extra, bool(body.get("replace")))

    @r.post("/api/admin/scamwatch/run")
    async def run_now(_: Any = Depends(require_auth)):
        return await sw.run()

    sw.routes = ["/api/f/scamwatch/report", "/api/f/scamwatch/report/{id}", "/api/f/scamwatch/lookalikes",
                 "/api/admin/scamwatch/lookalikes/{domain}/unblock", "/api/admin/scamwatch/watch",
                 "/api/admin/scamwatch/run"]
    return sw
