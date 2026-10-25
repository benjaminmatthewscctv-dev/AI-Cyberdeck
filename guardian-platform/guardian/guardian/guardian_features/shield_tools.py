"""Identity Shield tools (Part 8, module B): protective checks on things that were sent TO a family member.

Guardian checks what someone sent you; it does not investigate people. Everything here is about a message, number,
link, file, photo or string that reached the member, or about the member's own email aliases.

Routes (bearer device token unless noted; member = the phone asking):
    POST   /api/f/shield/headers      {raw}  pasted headers / "Show original" text / a shared .eml (<= 256 KB)
        -> {verdict, level, score, from, from_name, reply_to, return_path, display_name_spoof, brand_claimed,
            auth: {spf, dkim, dmarc, arc}, auth_detail: {spf_domain, dkim_domains, dmarc_policy, aligned},
            hops: [{from, by, ip, time, with}] (oldest first), origin_ip, origin_country? (only with a geo table),
            origin_network?, mismatches: [{id, text}], reasons, advice, stored: false}
    POST   /api/f/shield/number       {number, claim?: bank|agency|government|company|tech_support|family, said?}
        -> {valid, possible, e164, region, place, line_type: mobile|landline|voip|toll_free|premium|unknown,
            line_type_detail?, carrier?, caller_name?, timezone, timezones, score, level, reasons,
            reputation, advice, lookup: offline|twilio}
    POST   /api/f/shield/identify     {text}  -> {matches: [{type, label, value, masked, confidence, advice}], count,
                                                  top, advice}
    POST   /api/f/shield/site-history {url}   -> {domain, first_seen, days_online, registered_days?, score, reasons,
                                                  links: {wayback, archive_today}}
    POST   /api/f/shield/lookat       {url}   -> 202 {scan_id, status: "pending", poll} | 503 {message} (no URLSCAN_KEY)
    GET    /api/f/shield/lookat/{scan_id}     -> {status: pending|done|failed, verdict, malicious, score, categories,
                                                  brands, screenshot_url, final_host, advice}
    POST   /api/f/shield/file         {sha256} -> {sha256, known_bad, suspicious, detections, engines, family, sources,
                                                   verdict, advice} | 503 {message} (no hash lookup configured)
    GET    /api/f/shield/aliases               -> {providers: {simplelogin, addy, trail?}, presence_required, aliases: [{id,
                                                   provider, alias, site, enabled, created, off_reason, exposed, suggest_off}]}
    POST   /api/f/shield/aliases      {site, provider?}       presence token -> 201 {alias}
    POST   /api/f/shield/aliases/{id} {enabled, reason?}      -> {alias}
    DELETE /api/f/shield/aliases/{id}                         presence token -> {deleted: true, id}
    GET    /api/f/shield/image   -> {tools: [kind image], steps, safety}   reverse image search link-outs
    GET    /api/f/shield/canary  -> {tools: [kind canary], steps, safety}  canary tripwire guide
    GET    /api/f/shield/catalog (device or admin) -> {tools, excluded, wont_do}
    GET    /api/f/shield/status  (device or admin) -> {enrichers: {...: bool}, presence, phonenumbers, geo}

Extra signals wired into other modules (registered at mount, all optional):
    * Checker.link_signals += Wayback first-seen ("This shop first appeared online 6 days ago") and, with
      CHECKPHISH_KEY, a CheckPhish scan. Both budgeted (rate + time) and cached. Reply keys: site_history, checkphish.
    * deps["download_hash_check"] = MetaDefender hash lookup (METADEFENDER_KEY) for /api/f/downloads/scan;
      filescan.hash_reputation also asks MetaDefender on the PC when the key is in that process's environment.

Owner keys (env, Quick setup allow-list): METADEFENDER_KEY, CHECKPHISH_KEY, URLSCAN_KEY, SIMPLELOGIN_KEY, ADDY_KEY,
TWILIO_ACCOUNT_SID + TWILIO_AUTH_TOKEN. Optional extras: SIMPLELOGIN_URL / ADDY_URL (self-hosted), ADDY_DOMAIN
(default anonaddy.me), GEOIP_COUNTRY_DB (a GeoLite2-Country.mmdb; used only if `maxminddb` is installed).

Privacy and safety:
    * Headers, strings and numbers are worked on in memory and never stored. Card numbers, SSNs, IBANs and gift-card
      codes are masked in the reply and never logged. The checks log only {feature, score, level, category}.
    * Only the suspicious link (scheme + host + path; anything after ? or # removed), a file fingerprint, a website
      name, or the number that contacted the member is ever sent to a third party, and only to the fixed services above.
      No name, address, date of birth or the member's own phone/email goes out. Private/LAN links are refused.
    * urlscan.io scans are always "unlisted", never public.
    * Alias addresses are encrypted at rest (Fernet, <DATA_DIR>/shield_aliases.key, 0600). Creating or deleting an
      alias needs a presence token from identity.require_presence(action) (builder A). When identity.py is absent the
      routes run without it and say so (`presence_required: false`).
    * Rules only: nothing pasted here is shown to the AI model, so instructions hidden in headers can't steer it.

Optional deps: shield_env (dict, default os.environ), shield_transport (httpx transport; tests), shield_geo
(ip -> country code), shield_wayback_fetcher (async (url, timeout) -> (status, text)), shield_now (clock),
require_presence (factory overriding identity.require_presence), identity_ledger (callable(**kw) for the action
ledger), settings (data_dir).
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from email.header import decode_header, make_header
from email.parser import HeaderParser
from email.policy import compat32
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, urlsplit, urlunsplit

import httpx
from fastapi import Body, Depends, HTTPException
from fastapi.responses import JSONResponse

from .. import heuristics
from ..domains import SHARED_HOSTING, registered_domain, split as split_domain
from . import checker as checker_mod
from .common import call, device_or_admin

log = logging.getLogger("guardian.features.shield")

SCHEMA = """
CREATE TABLE IF NOT EXISTS shield_aliases (
    id INTEGER PRIMARY KEY AUTOINCREMENT, member TEXT NOT NULL, provider TEXT NOT NULL, provider_id TEXT NOT NULL,
    alias_enc BLOB NOT NULL, site TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, created INTEGER NOT NULL,
    updated INTEGER NOT NULL, off_reason TEXT, UNIQUE (provider, provider_id));
CREATE INDEX IF NOT EXISTS ix_shield_aliases_member ON shield_aliases(member);
"""

DATA = Path(__file__).parent / "data"
CATALOG_FILE = DATA / "shield_catalog.json"
RANGES_FILE = DATA / "hosting_ranges.json"
KEY_FILE = "shield_aliases.key"
USER_AGENT = "GuardianShield/1.0 (personal safety check)"
MAX_RAW = 256 * 1024
MAX_TEXT = 4096
DAY = 86400

WAYBACK_CDX = "https://web.archive.org/cdx/search/cdx?url={domain}&limit=1&output=json"
WAYBACK_TIMEOUT = 2.5
WAYBACK_PER_10MIN = 30
CHECKPHISH_SCAN = "https://developers.checkphish.ai/api/neo/scan"
CHECKPHISH_STATUS = "https://developers.checkphish.ai/api/neo/scan/status"
CHECKPHISH_PER_HOUR = 20
CHECKPHISH_WAIT = 2.5
URLSCAN_SUBMIT = "https://urlscan.io/api/v1/scan/"
URLSCAN_RESULT = "https://urlscan.io/api/v1/result/{uuid}/"
URLSCAN_SHOT = "https://urlscan.io/screenshots/{uuid}.png"
METADEFENDER_HASH = "https://api.metadefender.com/v4/hash/{hash}"
TWILIO_LOOKUP = "https://lookups.twilio.com/v2/PhoneNumbers/{e164}?Fields=line_type_intelligence,caller_name"
TWILIO_PER_DAY = 50
SIMPLELOGIN_BASE = "https://app.simplelogin.io"
ADDY_BASE = "https://app.addy.io"
ADDY_DEFAULT_DOMAIN = "anonaddy.me"
PROVIDERS = ("simplelogin", "addy")

try:                                            # offline libphonenumber (pip install phonenumbers)
    import phonenumbers
    from phonenumbers import carrier as pn_carrier, geocoder as pn_geocoder, timezone as pn_timezone
except ImportError:  # pragma: no cover - the venv has it; degrade to the old rules if not
    phonenumbers = None


def _flat(v: Any) -> str:
    return " ".join(str(v or "").split())


def _decode(v: Any) -> str:
    s = str(v or "")
    try:
        s = str(make_header(decode_header(s)))
    except Exception:  # noqa: BLE001 - a malformed encoded-word stays as it was
        pass
    return _flat(s)


def _now(deps: dict | None = None) -> float:
    fn = (deps or {}).get("shield_now")
    return float(fn()) if fn else time.time()


# ====================================================================== 1. email header forensics
STRONG_START = re.compile(r"^(Delivered-To|Received|Return-Path|ARC-Seal|X-Received|Authentication-Results|"
                          r"Received-SPF|DKIM-Signature|X-Google-Smtp-Source|X-MS-Exchange-[A-Za-z-]+):", re.I | re.M)
ANY_START = re.compile(r"^(From|To|Subject|Date|Message-ID|MIME-Version|Reply-To|Sender|X-[A-Za-z0-9-]+):", re.I | re.M)
EMAIL_IN_TEXT = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
IPV4_RE = re.compile(r"(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![\d.])")
RESIDENTIAL_RE = re.compile(
    r"(^|[.\-])(dsl|adsl|vdsl|xdsl|dyn|dynamic|dhcp|pool|ppp|pppoe|cable|cpe|broadband|resi?|residential|home|"
    r"customer|client|fios|hsd\d*|dialup|wireless|mobile)([.\-\d]|$)|\d{1,3}[\-.]\d{1,3}[\-.]\d{1,3}[\-.]\d{1,3}", re.I)
AUTH_SUBMISSION = re.compile(r"\b(ESMTPSA|ESMTPA|ESMTPSA|LMTPSA|authenticated)\b", re.I)
RESULT_WORDS = {"pass", "fail", "softfail", "neutral", "none", "temperror", "permerror", "policy", "hardfail",
                "bestguesspass"}

# brands a display name can claim: heuristics' list plus the checker's, minus words that are also ordinary English
DISPLAY_BRANDS = sorted((set(heuristics.BRANDS) | set(checker_mod.BRANDS) | {"ups", "dhl", "att"})
                        - {"office", "windows", "outlook", "hotmail", "regions", "redstone", "meta", "gmail"},
                        key=len, reverse=True)
# extra domains a brand really sends mail from (on top of heuristics.BRANDS)
SENDER_DOMAINS = {
    "facebook": {"facebookmail.com"}, "instagram": {"mail.instagram.com", "facebookmail.com"},
    "ups": {"ups.com"}, "dhl": {"dhl.com"}, "att": {"att.com", "att.net", "emailff.att-mail.com"},
    "citi": {"citi.com", "citibank.com"}, "zelle": {"zellepay.com"}, "irs": {"irs.gov", "treasury.gov"},
    "amazon": {"amazon.co.uk", "amazon.ca", "amazon.de"}, "paypal": {"paypal.co.uk", "paypal.de"},
    "microsoft": {"microsoftstore.com"}, "apple": {"apple.com"}, "venmo": {"venmo.com"},
}
NICE = {"bankofamerica": "Bank of America", "wellsfargo": "Wells Fargo", "geeksquad": "Geek Squad",
        "socialsecurity": "Social Security", "cashapp": "Cash App", "capitalone": "Capital One",
        "usbank": "U.S. Bank", "bestbuy": "Best Buy", "steamcommunity": "Steam", "paypal": "PayPal",
        "icloud": "iCloud", "itunes": "iTunes", "linkedin": "LinkedIn", "docusign": "DocuSign", "mcafee": "McAfee",
        "citibank": "Citibank", "att": "AT&T", "fedex": "FedEx", "xfinity": "Xfinity", "coinbase": "Coinbase"}
SUSPECT_CATEGORIES = {"impersonation", "fake_support", "remote_access", "credential_harvest"}

_ranges_cache: list | None = None


def _nice(b: str) -> str:
    return NICE.get(b) or (b.upper() if len(b) <= 4 else b.title())


def _hosting_ranges() -> list[tuple[Any, str]]:
    global _ranges_cache
    if _ranges_cache is None:
        out = []
        try:
            data = json.loads(RANGES_FILE.read_text(encoding="utf-8"))
            for provider, cidrs in (data.get("ranges") or {}).items():
                for c in cidrs:
                    try:
                        out.append((ipaddress.ip_network(c, strict=False), provider))
                    except ValueError:
                        continue
        except (OSError, ValueError):
            out = []
        _ranges_cache = out
    return _ranges_cache


def hosting_provider(ip: str | None) -> str | None:
    try:
        a = ipaddress.ip_address(ip or "")
    except ValueError:
        return None
    return next((p for net, p in _hosting_ranges() if a.version == net.version and a in net), None)


def _brand_in_name(name: str) -> str | None:
    low = (name or "").lower()
    if "at&t" in low:
        return "att"
    words = re.findall(r"[a-z0-9]+", low)
    compact = "".join(words)
    for b in DISPLAY_BRANDS:
        if len(b) <= 5:
            if b in words:
                return b
        elif b in compact:
            return b
    return None


def is_official(brand: str, domain: str) -> bool:
    domain = (domain or "").lower().strip(".")
    if not domain:
        return False
    reg = registered_domain(domain)
    allowed = set(heuristics.BRANDS.get(brand, set())) | SENDER_DOMAINS.get(brand, set())
    if reg in allowed or domain in allowed:
        return True
    _, dom, suffix = split_domain(domain)
    tld = suffix.split(".")[-1] if suffix else ""
    return dom == brand and (suffix in heuristics.GENERIC_SUFFIXES or (len(tld) == 2 and tld not in heuristics.FREE_OR_ABUSED_CC))


def _domain_of(addr: str | None) -> str:
    return (addr or "").rpartition("@")[2].strip().strip("<>.").lower()


def _reg(domain: str) -> str:
    return registered_domain(domain) if domain else ""


def parse_raw_headers(raw: str):
    """The header block of pasted text: skips a "Show original" preamble, stops at the body. Raises ValueError."""
    text = (raw or "").replace("\r\n", "\n").replace("\r", "\n")
    m = STRONG_START.search(text) or ANY_START.search(text)
    if not m:
        raise ValueError("That doesn't look like email headers. In your email app choose \"Show original\" and copy all of it.")
    return HeaderParser(policy=compat32).parsestr(text[m.start():], headersonly=True)


def _auth_results(msg) -> tuple[dict, dict, bool]:
    """-> (auth {spf,dkim,dmarc,arc}, detail, present). Uses the TOP Authentication-Results (the receiving server's own);
    lower ones can be planted by the sender."""
    auth = {"spf": "missing", "dkim": "missing", "dmarc": "missing", "arc": "missing"}
    detail: dict[str, Any] = {"spf_domain": None, "dkim_domains": [], "dmarc_policy": None}
    present = False
    ars = msg.get_all("Authentication-Results") or []
    if ars:
        present = True
        dkims = []
        # one result per ";" segment; results quoted inside a comment (Gmail's "arc=pass (i=1 spf=pass ...)")
        # belong to an earlier hop and are ignored
        for seg in _flat(ars[0]).split(";"):
            m = re.match(r"\s*(spf|dkim|dmarc|arc)\s*=\s*([a-z]+)(.*)$", seg, re.I)
            if not m:
                continue
            method, result, rest = m.group(1).lower(), m.group(2).lower(), m.group(3)
            if result not in RESULT_WORDS:
                continue
            if method == "dkim":
                d = re.search(r"header\.(?:d|i)=@?([A-Za-z0-9.\-]+)", rest)
                dom = d.group(1).lower() if d else None
                dkims.append((result, dom if dom and "." in dom else None))
            elif auth[method] == "missing":
                auth[method] = "fail" if result == "hardfail" else result
                if method == "spf":
                    d = re.search(r"smtp\.mailfrom=(?:[^@\s;]*@)?([A-Za-z0-9.\-]+)", rest)
                    detail["spf_domain"] = d.group(1).lower() if d else None
                elif method == "dmarc":
                    p = re.search(r"\bp=([A-Za-z]+)", rest)
                    detail["dmarc_policy"] = p.group(1).lower() if p else None
        if dkims:
            auth["dkim"] = "pass" if any(r == "pass" for r, _ in dkims) else dkims[0][0]
            detail["dkim_domains"] = [d for r, d in dkims if d and r == "pass"] or [d for _, d in dkims if d]
    if auth["spf"] == "missing":
        rs = msg.get_all("Received-SPF") or []
        if rs:
            present = True
            first = _flat(rs[0])
            word = first.split(" ", 1)[0].lower() if first else ""
            if word in RESULT_WORDS:
                auth["spf"] = word
            d = re.search(r"envelope-from=\"?(?:[^@\s;\"]*@)?([A-Za-z0-9.\-]+)", first) or \
                re.search(r"domain of (?:[^@\s]*@)?([A-Za-z0-9.\-]+)", first)
            detail["spf_domain"] = detail["spf_domain"] or (d.group(1).lower().rstrip(".") if d else None)
    if auth["arc"] == "missing":
        best = None
        for seal in msg.get_all("ARC-Seal") or []:
            s = _flat(seal)
            i = re.search(r"\bi\s*=\s*(\d+)", s)
            cv = re.search(r"\bcv\s*=\s*([a-z]+)", s, re.I)
            if i and cv and (best is None or int(i.group(1)) > best[0]):
                best = (int(i.group(1)), cv.group(1).lower())
        if best:
            auth["arc"] = "fail" if best[1] == "fail" else ("pass" if best[1] == "pass" or best[0] == 1 else best[1])
    if ars:                                  # the receiving server checked, and this method simply wasn't there
        auth = {k: ("none" if v == "missing" else v) for k, v in auth.items()}
    return auth, detail, present


def _hops(msg) -> list[dict]:
    """Received headers, oldest first: {from, by, ip, time, with, rdns, authenticated}."""
    out = []
    for raw in msg.get_all("Received") or []:
        h = _flat(raw)
        body, sep, date = h.rpartition(";")
        if not sep:
            body, date = h, ""
        frm = re.search(r"\bfrom\s+(\S+)", body, re.I)
        by = re.search(r"\bby\s+(\S+)", body, re.I)
        from_part = body[frm.start():by.start()] if frm and by and by.start() > frm.start() else (body if not by else body[:by.start()])
        ip = None
        for cand in re.findall(r"\[(?:IPv6:)?([0-9A-Fa-f:.]+)\]", from_part) + IPV4_RE.findall(from_part):
            try:
                ip = str(ipaddress.ip_address(cand))
                break
            except ValueError:
                continue
        rdns = re.search(r"\(\s*([A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+)\.?\s*(?:\[|\))", from_part)
        with_ = re.search(r"\bwith\s+([A-Za-z0-9]+)", body, re.I)
        when = None
        if date.strip():
            try:
                dt = parsedate_to_datetime(re.sub(r"\s*\([A-Z]{2,5}\)\s*$", "", date.strip()))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                when = dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
            except (TypeError, ValueError, IndexError):
                when = None
        out.append({"from": frm.group(1).strip("()[];") if frm else None,
                    "by": by.group(1).strip("()[];") if by else None, "ip": ip, "time": when,
                    "with": with_.group(1).upper() if with_ else None,
                    "rdns": rdns.group(1).lower() if rdns else None,
                    "authenticated": bool(AUTH_SUBMISSION.search(body))})
    out.reverse()
    return out


def _is_public(ip: str | None) -> bool:
    try:
        return bool(ip) and ipaddress.ip_address(ip).is_global
    except ValueError:
        return False


HEADER_ADVICE = {
    "scam_likely": "This email is very likely fake. Don't click its links, reply, call its numbers or open attachments. "
                   "If it says it's from a company you use, open their app or type their website yourself.",
    "caution": "Something about where this email came from doesn't add up. Don't use its links or phone numbers: "
               "contact the company the way you normally would.",
    "looks_ok": "The sender passed the security checks and nothing looks forged. If it still asks for money, codes or "
                "secrecy, check with your circle first.",
}


def analyze_headers(raw: str, geo: Callable[[str], str | None] | None = None) -> dict:
    """Rules-only email header forensics. Pure: parses in memory, stores nothing, sends nothing anywhere."""
    msg = parse_raw_headers(raw)
    from_name, from_addr = parseaddr(_decode(msg.get("From", "")))
    from_name = _flat(from_name).strip("\"'")
    from_addr = from_addr.lower() or None
    reply_to = parseaddr(_decode(msg.get("Reply-To", "")))[1].lower() or None
    rp = _flat(msg.get("Return-Path", "")).strip("<> ").lower()
    return_path = rp if "@" in rp else None
    subject = _decode(msg.get("Subject", ""))
    from_dom = _domain_of(from_addr)
    auth, detail, present = _auth_results(msg)
    hops = _hops(msg)

    mismatches: list[dict] = []
    reasons: list[str] = []
    score, hard = 0, False

    def flag(mid: str, text: str, pts: int, mismatch: bool = True):
        nonlocal score
        score += pts
        if mismatch:
            mismatches.append({"id": mid, "text": text})
        if text not in reasons:
            reasons.append(text)

    # ---- alignment: does a passing check actually belong to the From domain?
    from_reg = _reg(from_dom)
    aligned = auth["dmarc"] == "pass" or \
        (auth["dkim"] == "pass" and any(_reg(d) == from_reg for d in detail["dkim_domains"] if d)) or \
        (auth["spf"] == "pass" and detail["spf_domain"] and _reg(detail["spf_domain"]) == from_reg)
    detail["aligned"] = bool(aligned and from_reg)

    if not from_addr:
        flag("no_sender", "The email has no proper sender address", 20)
    # ---- authentication
    if auth["dmarc"] == "fail":
        flag("dmarc_fail", "The sender's own domain says this email is not really from them (DMARC failed)", 35)
    if auth["spf"] in ("fail", "softfail"):
        flag("spf_fail", "The server that sent it isn't allowed to send for that address (SPF "
             f"{'failed' if auth['spf'] == 'fail' else 'soft-failed'})", 20 if auth["spf"] == "fail" else 10)
    if auth["dkim"] == "fail":
        flag("dkim_fail", "The email's tamper seal is broken (DKIM failed)", 20)
    if present and auth["spf"] != "pass" and auth["dkim"] != "pass" and auth["dmarc"] != "pass":
        flag("no_auth_pass", "It didn't pass any of the sender security checks", 15)

    # ---- display name pretending to be a brand / showing a different address
    brand = _brand_in_name(from_name)
    spoof = False
    if brand and from_dom and not is_official(brand, from_dom):
        spoof = True
        if from_reg in checker_mod.FREE_MAIL:
            flag("display_name_spoof", f"The name says {_nice(brand)} but it was sent from a personal {from_reg} account", 45)
        else:
            flag("display_name_spoof", f"The name says {_nice(brand)} but the address is {from_dom}, not a "
                 f"{_nice(brand)} website", 40)
    shown = EMAIL_IN_TEXT.search(from_name or "")
    if shown and from_addr and shown.group(0).lower() != from_addr:
        spoof = True
        flag("name_shows_other_address", f"The name shows {shown.group(0).lower()} but it really came from {from_addr}", 35)

    # ---- reply-to / return-path
    if reply_to and from_dom and _reg(_domain_of(reply_to)) != from_reg:
        rt_free = _reg(_domain_of(reply_to)) in checker_mod.FREE_MAIL
        flag("reply_to_differs", f"Replies would go to {reply_to}, not to the sender's address", 30 if rt_free and from_reg not in checker_mod.FREE_MAIL else 20)
    if return_path and from_dom and _reg(_domain_of(return_path)) != from_reg and not detail["aligned"]:
        flag("return_path_differs", f"Bounces go to {_domain_of(return_path)}, a different website from the sender", 5)

    # ---- look-alike sender / reply-to domains (the hostname heuristics)
    for who, dom in (("sender", from_dom), ("reply-to", _domain_of(reply_to))):
        if not dom or _reg(dom) in heuristics.ALL_OFFICIAL or _reg(dom) in checker_mod.FREE_MAIL:
            continue
        a = heuristics.analyze_hostname(dom)
        if a.score >= 30 and a.category in SUSPECT_CATEGORIES:
            flag("lookalike" if who == "sender" else "lookalike_reply_to",
                 f"The {who} address {dom}: {a.reasons[0][0].lower() + a.reasons[0][1:]}", min(40, a.score))

    # ---- where it really came from
    origin = next((h for h in hops if _is_public(h["ip"])), None)
    origin_ip = origin["ip"] if origin else None
    network = hosting_provider(origin_ip)
    if network:
        flag("origin_rented_server", f"It started on a rented server ({network}), not a mail company's system", 12)
    if origin and not origin["authenticated"]:
        name = origin["rdns"] or origin["from"] or ""
        if RESIDENTIAL_RE.search(name) and not network:
            flag("origin_home_connection", "It was sent straight from a home internet connection, not from a mail server", 15)
    stamps = [datetime.fromisoformat(h["time"].replace("Z", "+00:00")) for h in hops if h["time"]]
    if any((a - b).total_seconds() > 3600 for a, b in zip(stamps, stamps[1:])):   # a later hop stamped >1 h earlier
        flag("hops_out_of_order", "Some of its delivery stamps are out of order: part of the header may be faked", 10)

    # ---- subject cues (the checker's message rules, with the sender for the brand-on-free-mail check)
    if subject:
        sv = checker_mod.score_text(subject, from_addr)
        if sv["score"]:
            score += min(30, sv["score"])
            reasons += [f"Subject: {r}" for r in sv["reasons"][:3] if f"Subject: {r}" not in reasons]
            hard = hard or sv.get("hard", False)

    if auth["dmarc"] == "fail" and (spoof or brand):
        hard = True
    score = max(0, min(100, score))
    if hard:
        score = max(score, 70)
    lvl = checker_mod.level(score)
    advice = HEADER_ADVICE[lvl]
    if not present:
        advice += " Tip: for a fuller check, paste the complete headers from \"Show original\"."
    out = {"verdict": lvl, "level": lvl, "score": score, "from": from_addr, "from_name": from_name or None,
           "reply_to": reply_to, "return_path": return_path, "display_name_spoof": spoof,
           "brand_claimed": _nice(brand) if brand else None, "auth": auth, "auth_detail": detail,
           "hops": [{k: h[k] for k in ("from", "by", "ip", "time", "with")} for h in hops],
           "origin_ip": origin_ip, "mismatches": mismatches, "reasons": reasons, "advice": advice,
           "category": "impersonation" if spoof or any(m["id"].startswith("lookalike") for m in mismatches)
           else ("phishing" if score >= 40 else "none"), "stored": False, "hard": hard}
    if network:
        out["origin_network"] = network
    if geo and origin_ip:
        try:
            cc = geo(origin_ip)
        except Exception:  # noqa: BLE001 - the geo table is optional
            cc = None
        if cc:
            out["origin_country"] = cc
    return out


def default_geo(env: dict, data_dir: Path) -> Callable[[str], str | None] | None:
    """GeoLite2-Country lookup when `maxminddb` and an .mmdb are present; otherwise None (origin_country omitted)."""
    try:
        import maxminddb  # type: ignore
    except ImportError:
        return None
    path = Path(env.get("GEOIP_COUNTRY_DB") or (data_dir / "GeoLite2-Country.mmdb"))
    if not path.exists():
        return None
    try:
        reader = maxminddb.open_database(str(path))
    except Exception:  # noqa: BLE001
        return None

    def geo(ip: str) -> str | None:
        rec = reader.get(ip) or {}
        return ((rec.get("country") or {}).get("iso_code")) or None
    return geo


# ====================================================================== 2. phone number intelligence
LINE_TYPES = {"MOBILE": "mobile", "FIXED_LINE": "landline", "VOIP": "voip", "TOLL_FREE": "toll_free",
              "PREMIUM_RATE": "premium"}
TWILIO_TYPES = {"mobile": "mobile", "landline": "landline", "fixedVoip": "voip", "nonFixedVoip": "voip",
                "tollFree": "toll_free", "premium": "premium", "sharedCost": "premium"}
INSTITUTION_CLAIMS = {"bank", "agency", "government", "company", "tech_support"}
INSTITUTION_RE = re.compile(r"\b(bank|credit union|card services|fraud (team|department|dept)|irs|social security|ssa|"
                            r"medicare|police|sheriff|fbi|government|agency|treasury|customs|court|microsoft|apple|"
                            r"amazon|tech(nical)? support|geek squad)\b", re.I)
NUMBER_ADVICE = {
    "scam_likely": "Don't call back or answer. If they said they're your bank or a government office, hang up and call "
                   "the number on your card, statement or the official website.",
    "caution": "Be careful. Don't give codes, card numbers or money to this caller. Call the organisation back on a "
               "number you already have.",
    "looks_ok": "Nothing obvious stands out about this number. Anyone can fake caller ID, so still never give codes or "
                "money to someone who called you.",
}


def number_facts(number: str, default_region: str = "US") -> dict:
    """Offline libphonenumber facts: {valid, possible, e164, region, place, line_type, line_type_detail?, carrier?,
    timezone, timezones}."""
    facts: dict[str, Any] = {"valid": False, "possible": False, "e164": None, "region": None, "place": None,
                             "line_type": "unknown", "carrier": None, "timezone": None, "timezones": []}
    digits = re.sub(r"\D", "", number or "")
    if not (number or "").strip().startswith("+") and 3 <= len(digits) <= 6:
        facts["line_type_detail"] = "short_code"         # a texting short code (banks, pharmacies, 2FA, and some scams)
        return facts
    if phonenumbers is None:
        return facts
    try:
        n = phonenumbers.parse(number, default_region)
    except phonenumbers.NumberParseException:
        return facts
    facts["possible"] = phonenumbers.is_possible_number(n)
    facts["valid"] = phonenumbers.is_valid_number(n)
    facts["e164"] = phonenumbers.format_number(n, phonenumbers.PhoneNumberFormat.E164)
    facts["region"] = phonenumbers.region_code_for_number(n)
    facts["place"] = pn_geocoder.description_for_number(n, "en") or None
    t = phonenumbers.number_type(n)
    tname = next((k for k, v in vars(phonenumbers.PhoneNumberType).items() if v == t and k.isupper()), "UNKNOWN")
    facts["line_type"] = LINE_TYPES.get(tname, "unknown")
    if facts["line_type"] == "unknown" and tname != "UNKNOWN":
        facts["line_type_detail"] = tname.lower()
    facts["carrier"] = pn_carrier.name_for_number(n, "en") or None
    tzs = [z for z in pn_timezone.time_zones_for_number(n) if z and z != "Etc/Unknown"]
    tzs = tzs if len(tzs) <= 3 else []                  # a toll-free / non-geographic number lists every zone
    facts["timezones"] = tzs
    facts["timezone"] = tzs[0] if tzs else None
    return facts


def score_number(facts: dict, claim: str | None = None, said: str | None = None, reputation: dict | None = None,
                 home_region: str = "US", raw: str = "") -> dict:
    reasons, score = [], 0
    claimed_institution = (claim or "").lower() in INSTITUTION_CLAIMS or bool(said and INSTITUTION_RE.search(said))
    if facts.get("line_type_detail") == "short_code":
        reasons.append("This is a short code (a 5- or 6-digit texting number). Real companies use them, but so do "
                       "some scams: check what the message asks for")
    elif not facts["valid"]:
        if facts["possible"] or facts["e164"]:
            reasons.append("This isn't a number that can really be dialled: the caller ID was probably faked")
            score += 35
        else:
            reasons.append("That doesn't look like a phone number")
    lt = facts["line_type"]
    if lt == "premium":
        reasons.append("It's a premium-rate number: calling it back costs a lot of money")
        score += 45
    if lt == "voip":
        reasons.append("It's an internet phone line (VoIP), which anyone can get in minutes")
        score += 10
        if facts.get("voip_kind") == "nonFixedVoip":
            score += 10
    if claimed_institution and lt == "voip":
        reasons.append("Banks and government offices don't call from internet phone lines")
        score += 35
    if claimed_institution and not facts["valid"] and facts["e164"]:
        score += 15
    if facts["region"] and home_region and facts["region"] != home_region and facts["valid"]:
        where = facts.get("place") or facts["region"]
        reasons.append(f"The number is registered in {where}, outside your country")
        score += 20 if claimed_institution else 10
    one = checker_mod.score_phone(facts["e164"] or raw, None)
    if one["score"]:
        reasons += [r for r in one["reasons"] if r not in reasons]
        score += one["score"]
    if reputation:
        cat = str(reputation.get("category") or "unknown")
        if cat == "scam":
            reasons.append("Other Guardian families reported this number as a scam" +
                           (f" ({reputation['reason']})" if reputation.get("reason") else ""))
            score += 50
        elif cat in ("spam", "robocall"):
            reasons.append(f"Other Guardian families reported this number as {cat}")
            score += 25
    score = max(0, min(100, score))
    lvl = checker_mod.level(score)
    return {"score": score, "level": lvl, "reasons": reasons, "advice": NUMBER_ADVICE[lvl],
            "category": "callback_scam" if lt == "premium" else ("impersonation" if claimed_institution and score >= 40
                                                                 else ("suspicious_number" if score else "none"))}


# ====================================================================== 6. "what is this string?"
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
BECH32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
IBAN_LEN = {"AD": 24, "AE": 23, "AL": 28, "AT": 20, "AZ": 28, "BA": 20, "BE": 16, "BG": 22, "BH": 22, "BR": 29,
            "BY": 28, "CH": 21, "CR": 22, "CY": 28, "CZ": 24, "DE": 22, "DK": 18, "DO": 28, "EE": 20, "EG": 29,
            "ES": 24, "FI": 18, "FO": 18, "FR": 27, "GB": 22, "GE": 22, "GI": 23, "GL": 18, "GR": 27, "GT": 28,
            "HR": 21, "HU": 28, "IE": 22, "IL": 23, "IQ": 23, "IS": 26, "IT": 27, "JO": 30, "KW": 30, "KZ": 20,
            "LB": 28, "LC": 32, "LI": 21, "LT": 20, "LU": 20, "LV": 21, "LY": 25, "MC": 27, "MD": 24, "ME": 22,
            "MK": 19, "MR": 27, "MT": 31, "MU": 30, "NL": 18, "NO": 15, "PK": 24, "PL": 28, "PS": 29, "PT": 25,
            "QA": 29, "RO": 24, "RS": 22, "SA": 24, "SC": 31, "SD": 18, "SE": 24, "SI": 19, "SK": 24, "SM": 27,
            "ST": 25, "SV": 28, "TL": 23, "TN": 24, "TR": 26, "UA": 29, "VA": 22, "VG": 24, "XK": 20}
ADVICE_ID = {
    "gift_card": "This looks like a gift card code. Someone asked you for a gift card code? That's the scam. No real "
                 "company, government office or family emergency is paid with gift card codes. Don't send it. If you "
                 "already did, call the card company on the number on the back of the card right away.",
    "card": "This is a payment card number. Never read it, text it or type it for someone who contacted you. If you "
            "already shared it, call the number on the back of the card and ask for a new card.",
    "ssn": "This looks like a Social Security number. Real agencies and banks never ask for it by text, email or a "
           "call they started. If you shared it, freeze your credit at Equifax, Experian and TransUnion.",
    "crypto": "This is a cryptocurrency wallet address. Anyone asking you to send money here, to \"protect\" your "
              "savings, pay a fine or fix your computer, is a scammer. Crypto payments can't be undone.",
    "iban": "This is an international bank account number (IBAN). Only send money to it if you checked the account "
            "with the person by a phone number you already had, never one from the same message.",
    "routing": "This is a bank routing number. It names a bank, not an account, and is printed on checks. Never give "
               "it together with your account number to someone who contacted you.",
    "otp": "This looks like a one-time code. Never read a code to anyone who called, texted or emailed you. That's how "
           "accounts get taken over.",
    "url": "This is a web link. Check it with \"Is this legit?\" before you open it.",
    "email": "This is an email address. If a message from it asks for money or codes, check it with \"Is this legit?\".",
    "phone": "This is a phone number. Use \"Who's this number?\" to check it before you call back.",
    "ip": "This is an internet address. If someone asked you to type it into a remote-control app, stop: that's how "
          "computer scams start.",
    "ip_private": "This is an address inside a home network (like a router or printer). It's not secret.",
    "tracking": "This looks like a delivery tracking number. Look it up only on the carrier's own website or app, never "
                "through a link in a text or email.",
}
SEVERITY = ["gift_card", "card", "ssn", "crypto", "iban", "otp", "routing", "ip", "url", "phone", "email", "tracking",
            "ip_private"]
CARD_RE = re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])")
SSN_DASHED = re.compile(r"(?<![\d-])(\d{3})[- ](\d{2})[- ](\d{4})(?![\d-])")
NINE = re.compile(r"(?<!\d)\d{9}(?!\d)")
IBAN_RE = re.compile(r"\b([A-Z]{2}\d{2}(?: ?[A-Z0-9]){11,30})", re.I)
EMAIL_ID = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}\b")
IPV6_RE = re.compile(r"(?<![\w:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![\w:])")
ETH_RE = re.compile(r"\b0x[a-fA-F0-9]{40}\b")
B58_RE = re.compile(r"\b[13LMT][1-9A-HJ-NP-Za-km-z]{25,34}\b")
BECH_RE = re.compile(r"\b(bc1|ltc1)[ac-hj-np-z02-9]{11,71}\b", re.I)
XMR_RE = re.compile(r"\b[48][0-9AB][1-9A-HJ-NP-Za-km-z]{93}\b")
TRACKING = [
    (re.compile(r"\b1Z[0-9A-Z]{16}\b"), "UPS tracking number", "sure"),
    (re.compile(r"\bTBA\d{12}\b"), "Amazon tracking number", "sure"),
    (re.compile(r"\b[A-Z]{2}\d{9}US\b"), "USPS international tracking number", "sure"),
    (re.compile(r"(?<!\d)9[2-5]\d{18,20}(?!\d)"), "USPS tracking number", "likely"),
    (re.compile(r"\bJJD\d{18}\b"), "DHL tracking number", "likely"),
    (re.compile(r"(?<![\d-])(?:\d{12}|\d{15})(?![\d-])"), "Could be a FedEx tracking number", "possible"),
]
GIFT = [
    (re.compile(r"\bX[A-Z0-9]{15}\b"), "Looks like an Apple gift card code"),
    (re.compile(r"\b[A-Z0-9]{5}-[A-Z0-9]{5}-[A-Z0-9]{5}\b"), "Looks like a Steam gift card code"),
    (re.compile(r"\b[A-Z0-9]{4}-[A-Z0-9]{6}-[A-Z0-9]{4,5}\b"), "Looks like an Amazon gift card code"),
    (re.compile(r"\b[A-Z0-9]{4}(?:[- ][A-Z0-9]{4}){4}\b|\b[A-Z0-9]{20}\b"), "Looks like a Google Play gift card code"),
    (re.compile(r"\b[A-Z0-9]{4}(?:-[A-Z0-9]{4}){2,3}\b"), "Looks like a gift card or voucher code"),
]
OTP_RE = re.compile(r"^\s*(?:G-)?\d{4,8}\s*$")


def luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = ord(ch) - 48
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def card_network(d: str) -> str | None:
    n2, n4, n6 = int(d[:2]), int(d[:4]), int(d[:6])
    if d[0] == "4" and len(d) in (13, 16, 19):
        return "Visa"
    if (51 <= n2 <= 55 or 2221 <= n4 <= 2720) and len(d) == 16:
        return "Mastercard"
    if n2 in (34, 37) and len(d) == 15:
        return "American Express"
    if (d.startswith("6011") or d.startswith("65") or 644 <= int(d[:3]) <= 649 or 622126 <= n6 <= 622925) and len(d) in (16, 19):
        return "Discover"
    if 3528 <= n4 <= 3589 and len(d) in (16, 19):
        return "JCB"
    if (n2 in (36, 38, 39) or 300 <= int(d[:3]) <= 305) and len(d) in (14, 16, 19):
        return "Diners Club"
    if n2 == 62 and len(d) in (16, 17, 18, 19):
        return "UnionPay"
    return None


def iban_ok(s: str) -> bool:
    s = s.replace(" ", "").upper()
    if IBAN_LEN.get(s[:2]) != len(s):
        return False
    r = s[4:] + s[:4]
    try:
        return int("".join(str(int(c, 36)) for c in r)) % 97 == 1
    except ValueError:
        return False


def aba_ok(d: str) -> bool:
    if len(d) != 9 or not d.isdigit():
        return False
    p = int(d[:2])
    if not (0 <= p <= 12 or 21 <= p <= 32 or 61 <= p <= 72 or p == 80):
        return False
    w = [3, 7, 1] * 3
    return sum(int(c) * k for c, k in zip(d, w)) % 10 == 0


def ssn_ok(a: str, g: str, s: str) -> bool:
    return a not in ("000", "666") and not a.startswith("9") and g != "00" and s != "0000"


def b58check(s: str) -> bytes | None:
    n = 0
    for ch in s:
        i = B58.find(ch)
        if i < 0:
            return None
        n = n * 58 + i
    full = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    full = b"\0" * (len(s) - len(s.lstrip("1"))) + full
    if len(full) < 5:
        return None
    payload, chk = full[:-4], full[-4:]
    return payload if hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4] == chk else None


def _bech32_polymod(values) -> int:
    gen = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
    chk = 1
    for v in values:
        b = chk >> 25
        chk = ((chk & 0x1FFFFFF) << 5) ^ v
        for i in range(5):
            chk ^= gen[i] if (b >> i) & 1 else 0
    return chk


def bech32_ok(addr: str) -> bool:
    a = addr.lower()
    pos = a.rfind("1")
    hrp, data = a[:pos], [BECH32.find(c) for c in a[pos + 1:]]
    if pos < 1 or len(data) < 6 or -1 in data:
        return False
    exp = [ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp]
    return _bech32_polymod(exp + data) in (1, 0x2BC830A3)


def _mask_tail(s: str, keep: int = 4) -> str:
    return "•••• " + s[-keep:]


def identify(text: str) -> dict:
    """Offline, pywhat-style identification of strings in `text`. Pure; nothing is stored or logged."""
    text = (text or "")[:MAX_TEXT]
    found: list[dict] = []
    taken: list[tuple[int, int]] = []

    def free(a: int, b: int) -> bool:
        return all(b <= x or a >= y for x, y in taken)

    def add(span, typ, label, value, masked, confidence="sure", advice_key=None):
        if not free(*span):
            return
        taken.append(span)
        found.append({"type": typ, "label": label, "value": value, "masked": masked, "confidence": confidence,
                      "advice": ADVICE_ID[advice_key or typ]})

    # checksummed numbers first (cards, IBANs), then gift card codes: case-sensitive shapes with letters AND digits
    for m in CARD_RE.finditer(text):
        d = re.sub(r"\D", "", m.group(0))
        net = card_network(d) if 13 <= len(d) <= 19 else None
        if net and luhn_ok(d):
            add(m.span(), "card", f"{net} card number", _mask_tail(d), True)
    for m in IBAN_RE.finditer(text):
        want = IBAN_LEN.get(m.group(1)[:2].upper())
        if not want:
            continue
        got, end = [], m.start(1)
        for i in range(m.start(1), m.end(1)):            # the first `want` letters/digits, spaces allowed between
            if text[i] != " ":
                got.append(text[i].upper())
                end = i + 1
            if len(got) == want:
                break
        iban = "".join(got)
        if len(iban) == want and (end >= len(text) or not text[end].isalnum()) and iban_ok(iban):
            add((m.start(1), end), "iban", "International bank account number (IBAN)", f"{iban[:4]} •••• {iban[-4:]}", True)
    for rx, label in GIFT:
        for m in rx.finditer(text):
            core = re.sub(r"[- ]", "", m.group(0))
            if sum(c.isdigit() for c in core) >= 2 and sum(c.isalpha() for c in core) >= 2:
                add(m.span(), "gift_card", label, core[:4] + "••••", True, "likely")
    for m in SSN_DASHED.finditer(text):
        if ssn_ok(*m.groups()):
            add(m.span(), "ssn", "Looks like a Social Security number", f"•••-••-{m.group(3)}", True, "likely")
    for m in NINE.finditer(text):
        d = m.group(0)
        if aba_ok(d):
            add(m.span(), "routing", "US bank routing number", d, False, "likely")
        elif text.strip() == d and ssn_ok(d[:3], d[3:5], d[5:]):
            add(m.span(), "ssn", "Could be a Social Security number", f"•••-••-{d[5:]}", True, "possible")
    for m in ETH_RE.finditer(text):
        add(m.span(), "crypto", "Ethereum (ETH) wallet address", m.group(0), False, "likely")
    for m in BECH_RE.finditer(text):
        if bech32_ok(m.group(0)):
            coin = "Bitcoin (BTC)" if m.group(1).lower() == "bc1" else "Litecoin (LTC)"
            add(m.span(), "crypto", f"{coin} wallet address", m.group(0), False)
    for m in XMR_RE.finditer(text):
        add(m.span(), "crypto", "Monero (XMR) wallet address", m.group(0), False, "likely")
    for m in B58_RE.finditer(text):
        p = b58check(m.group(0))
        if not p or len(p) != 21:
            continue
        coin = {0x00: "Bitcoin (BTC)", 0x05: "Bitcoin (BTC) or Litecoin (LTC)", 0x30: "Litecoin (LTC)",
                0x32: "Litecoin (LTC)", 0x41: "TRON (TRX)"}.get(p[0])
        if coin:
            add(m.span(), "crypto", f"{coin} wallet address", m.group(0), False)
    for m in EMAIL_ID.finditer(text):
        add(m.span(), "email", "Email address", m.group(0), False)
    for m in checker_mod.URL_RE.finditer(text):
        val = m.group(0).rstrip(".,);")
        if "@" in val or IPV4_RE.fullmatch(val):
            continue
        host = urlsplit(val if "://" in val else "http://" + val).hostname or val
        add((m.start(), m.start() + len(val)), "url", f"Web link to {host}", val, False)
    for rx in (IPV4_RE, IPV6_RE):
        for m in rx.finditer(text):
            try:
                ip = ipaddress.ip_address(m.group(0))
            except ValueError:
                continue
            private = not ip.is_global
            add(m.span(), "ip", "Home-network address" if private else "Internet (IP) address", str(ip), False,
                advice_key="ip_private" if private else "ip")
    for rx, label, conf in TRACKING:
        for m in rx.finditer(text):
            add(m.span(), "tracking", label, m.group(0), False, conf)
    if phonenumbers is not None:
        try:
            for pm in phonenumbers.PhoneNumberMatcher(text, "US"):
                e164 = phonenumbers.format_number(pm.number, phonenumbers.PhoneNumberFormat.E164)
                add((pm.start, pm.end), "phone", "Phone number", e164, False)
        except Exception:  # noqa: BLE001
            pass
    if OTP_RE.match(text) and not found:
        add((0, len(text)), "otp", "Looks like a one-time code", "••••", True, "likely")
    found.sort(key=lambda f: SEVERITY.index(f["type"]))
    top = found[0] if found else None
    return {"matches": found, "count": len(found), "top": top["type"] if top else None,
            "advice": top["advice"] if top else "Guardian doesn't recognise this. If someone asked you for it, or to "
                                                 "send money to it, check with your circle first."}


# ====================================================================== helpers for outbound lookups
def public_url(url: str) -> str:
    """scheme://host/path only (no user info, query or fragment), http(s), public host. Raises ValueError."""
    u = (url or "").strip()
    if not u:
        raise ValueError("Paste the link to check")
    if not u.lower().startswith(("http://", "https://")):
        u = "http://" + u
    p = urlsplit(u)
    host = (p.hostname or "").lower()
    if not host or "." not in host or checker_mod._private_host(u):
        raise ValueError("That link points inside a home network, so it can't be checked from outside")
    netloc = host if not p.port else f"{host}:{p.port}"
    return urlunsplit((p.scheme.lower(), netloc, p.path or "/", "", ""))


def _site_key(host: str) -> str:
    reg = registered_domain(host)
    return host if reg in SHARED_HOSTING else reg


class Bucket:
    """A tiny rate budget: at most `n` uses per `per` seconds."""

    def __init__(self, n: int, per: float, now: Callable[[], float]):
        self.n, self.per, self.now, self.hits = n, per, now, []

    def take(self) -> bool:
        t = self.now()
        self.hits = [h for h in self.hits if h > t - self.per]
        if len(self.hits) >= self.n:
            return False
        self.hits.append(t)
        return True


class ProviderError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


# ====================================================================== the shield
class Shield:
    def __init__(self, store, deps: dict):
        self.store, self.deps = store, deps
        store.ensure(SCHEMA)
        self.transport = deps.get("shield_transport")
        self.now = deps.get("shield_now") or time.time
        self._fernet = None
        self._wayback_cache: dict[str, tuple[float, dict]] = {}
        self._wayback_bucket = Bucket(WAYBACK_PER_10MIN, 600, self.now)
        self._phish_cache: dict[str, tuple[float, dict]] = {}
        self._phish_jobs: dict[str, tuple[float, str]] = {}
        self._phish_bucket = Bucket(CHECKPHISH_PER_HOUR, 3600, self.now)
        self._twilio_cache: dict[str, tuple[float, dict]] = {}
        self._twilio_bucket = Bucket(TWILIO_PER_DAY, DAY, self.now)
        self._hash_cache: dict[str, tuple[float, dict | None]] = {}
        self._scans: dict[str, tuple[str, float]] = {}
        self.wayback_fetcher = deps.get("shield_wayback_fetcher") or self._wayback_fetch
        self.presence_available = False
        # Other modules' alias makers (Part 8B: "trail", the household's own alias domain), registered at their mount:
        # name -> object with label, available(), async create(member=, site=, **extra) -> {provider_id, email, enabled},
        # async enable(pid, on) -> {enabled}, async delete(pid) -> {deleted}. Listed and gated exactly like the others.
        self.alias_providers: dict[str, Any] = {}
        geo = deps.get("shield_geo")
        self.geo = geo if geo is not None else default_geo(self.env, self.data_dir)

    # ---- environment
    @property
    def env(self) -> dict:
        e = self.deps.get("shield_env")
        return e if e is not None else os.environ

    def key(self, name: str) -> str:
        return str(self.env.get(name) or "").strip()

    @property
    def data_dir(self) -> Path:
        s = self.deps.get("settings")
        d = getattr(s, "data_dir", None) if s is not None else None
        return Path(str(d)) if d else Path(os.environ.get("DATA_DIR") or "data")

    def enrichers(self) -> dict:
        return {"twilio": bool(self.key("TWILIO_ACCOUNT_SID") and self.key("TWILIO_AUTH_TOKEN")),
                "metadefender": bool(self.key("METADEFENDER_KEY")), "checkphish": bool(self.key("CHECKPHISH_KEY")),
                "urlscan": bool(self.key("URLSCAN_KEY")), "simplelogin": bool(self.key("SIMPLELOGIN_KEY")),
                "addy": bool(self.key("ADDY_KEY")), "wayback": True}

    async def _req(self, method: str, url: str, *, timeout: float = 6.0, **kw) -> httpx.Response:
        async with httpx.AsyncClient(transport=self.transport, timeout=timeout, follow_redirects=False,
                                     headers={"user-agent": USER_AGENT}) as c:
            return await c.request(method, url, **kw)

    # ---- 1. headers
    def headers(self, raw: str) -> dict:
        return analyze_headers(raw, self.geo)

    # ---- 2. numbers
    async def number(self, number: str, claim: str | None = None, said: str | None = None,
                     region: str = "US") -> dict:
        facts = number_facts(number, region or "US")
        lookup = "offline"
        if facts["valid"] and self.enrichers()["twilio"]:
            tw = await self._twilio(facts["e164"])
            if tw:
                lookup = "twilio"
                if tw.get("line_type"):
                    facts["line_type"] = tw["line_type"]
                    facts["voip_kind"] = tw.get("raw_type")
                facts["carrier"] = tw.get("carrier") or facts["carrier"]
                if tw.get("caller_name"):
                    facts["caller_name"] = tw["caller_name"]
        rep = None
        chk = self.deps.get("checker")
        lookup_caller = getattr(chk, "lookup_caller", None) if chk is not None else None
        lookup_caller = lookup_caller or self.deps.get("lookup_caller")
        if lookup_caller and (facts["e164"] or number):
            try:
                rep = await call(lookup_caller, facts["e164"] or number)
            except Exception:  # noqa: BLE001 - reputation is an extra
                rep = None
        v = score_number(facts, claim, said, rep, region or "US", number)
        out = {k: facts.get(k) for k in ("valid", "possible", "e164", "region", "place", "line_type", "carrier",
                                         "timezone", "timezones")}
        if facts.get("line_type_detail"):
            out["line_type_detail"] = facts["line_type_detail"]
        if facts.get("caller_name"):
            out["caller_name"] = facts["caller_name"]
        out.update(v)
        out["reputation"] = rep
        out["lookup"] = lookup
        return out

    async def _twilio(self, e164: str) -> dict | None:
        hit = self._twilio_cache.get(e164)
        if hit and hit[0] > self.now():
            return hit[1]
        if not self._twilio_bucket.take():
            return None
        try:
            r = await self._req("GET", TWILIO_LOOKUP.format(e164=quote(e164)), timeout=4.0,
                                auth=(self.key("TWILIO_ACCOUNT_SID"), self.key("TWILIO_AUTH_TOKEN")))
        except httpx.HTTPError:
            return None
        if r.status_code != 200:
            if r.status_code in (401, 403):
                log.warning("Twilio Lookup refused the configured credentials")
            return None
        try:
            d = r.json()
        except ValueError:
            return None
        lti = d.get("line_type_intelligence") or {}
        cn = d.get("caller_name") or {}
        raw_type = lti.get("type")
        res = {"line_type": TWILIO_TYPES.get(raw_type, "unknown" if raw_type else None), "raw_type": raw_type,
               "carrier": lti.get("carrier_name"), "caller_name": cn.get("caller_name")}
        self._twilio_cache[e164] = (self.now() + DAY, res)
        return res

    # ---- 3. site history (Wayback CDX first-seen) — also a checker link signal
    async def _wayback_fetch(self, url: str, timeout: float) -> tuple[int, str] | None:
        try:
            r = await self._req("GET", url, timeout=timeout)
            return r.status_code, r.text
        except httpx.HTTPError:
            return None

    async def site_history(self, url: str) -> dict:
        host = urlsplit(public_url(url)).hostname or ""
        key = _site_key(host)
        hit = self._wayback_cache.get(key)
        if hit and hit[0] > self.now():
            return hit[1]
        res: dict[str, Any] = {"domain": key, "first_seen": None, "days_online": None, "known": None,
                               "links": {"wayback": f"https://web.archive.org/web/*/{key}",
                                         "archive_today": f"https://archive.ph/{key}"}}
        if not self._wayback_bucket.take():
            return res
        got = None
        try:
            got = await asyncio.wait_for(self.wayback_fetcher(WAYBACK_CDX.format(domain=quote(key)), WAYBACK_TIMEOUT),
                                         WAYBACK_TIMEOUT + 0.5)
        except Exception:  # noqa: BLE001
            got = None
        ttl = 600
        if got and got[0] == 200:
            try:
                rows = json.loads(got[1] or "[]")
            except ValueError:
                rows = None
            if isinstance(rows, list):
                ttl = 7 * DAY
                res["known"] = len(rows) >= 2
                if len(rows) >= 2:
                    head = rows[0]
                    idx = head.index("timestamp") if isinstance(head, list) and "timestamp" in head else 1
                    ts = str(rows[1][idx])[:8]
                    try:
                        first = datetime.strptime(ts, "%Y%m%d").replace(tzinfo=timezone.utc)
                        res["first_seen"] = first.date().isoformat()
                        res["days_online"] = max(0, int((self.now() - first.timestamp()) // DAY))
                    except ValueError:
                        res["known"] = None
        try:
            from .. import rdap
            age = rdap._cache.get(registered_domain(host))
            if age and age[0] > time.time() and age[1] is not None:
                res["registered_days"] = age[1]
        except Exception:  # noqa: BLE001
            pass
        self._wayback_cache[key] = (self.now() + ttl, res)
        if len(self._wayback_cache) > 20000:
            self._wayback_cache.clear()
        return res

    @staticmethod
    def history_points(h: dict) -> tuple[int, list[str]]:
        days, reasons = h.get("days_online"), []
        reg = h.get("registered_days")
        tail = f" (its name was registered {reg} days ago)" if reg is not None and reg < 365 else ""
        if days is not None:
            if days < 14:
                reasons.append(f"This site first appeared online {days} day{'s' if days != 1 else ''} ago{tail}: brand-new shops are a common scam")
                return 25, reasons
            if days < 60:
                reasons.append(f"This site first appeared online only {days} days ago{tail}")
                return 12, reasons
            return 0, reasons
        if h.get("known") is False:
            reasons.append(f"The Internet Archive has never seen this site: it may be brand new{tail}")
            return 10, reasons
        return 0, reasons

    async def wayback_signal(self, url: str) -> dict | None:
        try:
            host = urlsplit(public_url(url)).hostname or ""
        except ValueError:
            return None
        if registered_domain(host) in heuristics.ALL_OFFICIAL:
            return None
        h = await self.site_history(url)
        pts, reasons = self.history_points(h)
        extra = {"site_history": {"domain": h["domain"], "first_seen": h["first_seen"], "days_online": h["days_online"],
                                  "archive": h["links"]["archive_today"], "wayback": h["links"]["wayback"]}}
        return {"score": pts, "reasons": reasons, "category": "new_site" if pts else None, "extra": extra}

    # ---- 4a. CheckPhish (link checker signal)
    async def checkphish_signal(self, url: str) -> dict | None:
        key = self.key("CHECKPHISH_KEY")
        if not key:
            return None
        try:
            u = public_url(url)
        except ValueError:
            return None
        if registered_domain(urlsplit(u).hostname or "") in heuristics.ALL_OFFICIAL:
            return None
        hit = self._phish_cache.get(u)
        if hit and hit[0] > self.now():
            return hit[1]
        deadline = time.monotonic() + CHECKPHISH_WAIT
        job = self._phish_jobs.get(u)
        job_id = job[1] if job and job[0] > self.now() else None
        try:
            if not job_id:
                if not self._phish_bucket.take():
                    return None
                r = await self._req("POST", CHECKPHISH_SCAN, timeout=CHECKPHISH_WAIT,
                                    json={"apiKey": key, "urlInfo": {"url": u}, "scanType": "quick"})
                if r.status_code != 200:
                    return None
                job_id = (r.json() or {}).get("jobID")
                if not job_id:
                    return None
                self._phish_jobs[u] = (self.now() + 3600, job_id)
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                s = await self._req("POST", CHECKPHISH_STATUS, timeout=max(0.2, left),
                                    json={"apiKey": key, "jobID": job_id, "insights": True})
                d = s.json() if s.status_code == 200 else {}
                if str(d.get("status", "")).upper() == "DONE":
                    break
                await asyncio.sleep(min(0.7, max(0.0, deadline - time.monotonic())))
        except (httpx.HTTPError, ValueError):
            return None
        self._phish_jobs.pop(u, None)
        disp = str(d.get("disposition") or "unknown").lower()
        brand = d.get("brand") if d.get("brand") not in (None, "", "unknown") else None
        if disp == "phish":
            res = {"score": 50, "category": "phishing",
                   "reasons": ["A fake-website scanner (CheckPhish) says this page is phishing" +
                               (f", pretending to be {brand}" if brand else "")]}
        elif disp == "suspicious":
            res = {"score": 20, "category": "phishing", "reasons": ["A fake-website scanner (CheckPhish) finds this page suspicious"]}
        else:
            res = {"score": 0, "reasons": []}
        res["extra"] = {"checkphish": {"disposition": disp, "brand": brand}}
        self._phish_cache[u] = (self.now() + 6 * 3600, res)
        return res

    # ---- 4b. urlscan.io unlisted ("Look at it safely")
    async def lookat_submit(self, member: str, url: str) -> dict:
        key = self.key("URLSCAN_KEY")
        if not key:
            raise ProviderError(503, "Safe preview isn't switched on for this Guardian yet (the owner adds a urlscan.io key in Quick setup).")
        u = public_url(url)
        try:
            r = await self._req("POST", URLSCAN_SUBMIT, timeout=8.0, headers={"API-Key": key},
                                json={"url": u, "visibility": "unlisted"})
        except httpx.HTTPError:
            raise ProviderError(502, "Couldn't reach the safe-preview service. Try again in a minute.") from None
        if r.status_code == 429:
            raise ProviderError(429, "The safe-preview service is busy. Try again in a few minutes.")
        if r.status_code in (401, 403):
            raise ProviderError(502, "The safe-preview key was refused. The owner can check it in Quick setup.")
        if r.status_code != 200:
            raise ProviderError(400, "That page couldn't be opened safely (it may not exist any more).")
        uuid = str((r.json() or {}).get("uuid") or "")
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", uuid):
            raise ProviderError(502, "The safe-preview service gave an answer Guardian didn't understand.")
        self._scans = {k: v for k, v in self._scans.items() if v[1] > self.now() - 3600}
        self._scans[uuid] = (member, self.now())
        return {"scan_id": uuid, "status": "pending", "poll": f"/api/f/shield/lookat/{uuid}",
                "message": "Opening it on urlscan.io's computers, not yours. This takes about 30 seconds."}

    async def lookat_result(self, member: str, uuid: str) -> dict:
        own = self._scans.get(uuid)
        if not own or own[0] != member:
            raise ProviderError(404, "No such safe look")
        try:
            r = await self._req("GET", URLSCAN_RESULT.format(uuid=uuid), timeout=6.0,
                                headers={"API-Key": self.key("URLSCAN_KEY")})
        except httpx.HTTPError:
            return {"status": "pending", "scan_id": uuid}
        if r.status_code == 404:
            return {"status": "pending", "scan_id": uuid}
        if r.status_code != 200:
            return {"status": "failed", "scan_id": uuid, "advice": "The safe look didn't finish. Treat the link with care."}
        d = r.json() or {}
        ov = (d.get("verdicts") or {}).get("overall") or {}
        brands = [b.get("name") if isinstance(b, dict) else str(b) for b in (ov.get("brands") or [])]
        malicious = bool(ov.get("malicious"))
        page = d.get("page") or {}
        score = int(ov.get("score") or 0)
        verdict = "scam_likely" if malicious else ("caution" if score > 0 else "looks_ok")
        advice = {"scam_likely": "urlscan.io says this page is harmful. Don't open it, and delete the message it came in.",
                  "caution": "urlscan.io found something odd about this page. Don't type passwords or card numbers into it.",
                  "looks_ok": "Nothing harmful was found, but a clean scan isn't a guarantee. Never enter codes or card "
                              "numbers on a page you reached from a message."}[verdict]
        return {"status": "done", "scan_id": uuid, "verdict": verdict, "malicious": malicious, "score": score,
                "categories": list(ov.get("categories") or []), "brands": [b for b in brands if b],
                "screenshot_url": (d.get("task") or {}).get("screenshotURL") or URLSCAN_SHOT.format(uuid=uuid),
                "final_host": page.get("domain"), "advice": advice}

    # ---- 4c. MetaDefender hash lookup (download guard + file checks)
    async def hash_check(self, sha256: str) -> dict | None:
        from .. import filescan
        key = self.key("METADEFENDER_KEY")
        h = (sha256 or "").strip().lower()
        if not key or not filescan.HASH_RE.match(h):
            return None
        hit = self._hash_cache.get(h)
        if hit and hit[0] > self.now():
            return hit[1]
        try:
            r = await self._req("GET", METADEFENDER_HASH.format(hash=h), timeout=6.0, headers={"apikey": key})
        except httpx.HTTPError:
            return None
        if r.status_code in (401, 403, 429):
            return None
        try:
            data = r.json()
        except ValueError:
            data = None
        res = filescan.parse_metadefender(r.status_code, data)
        if res is not None:
            self._hash_cache[h] = (self.now() + DAY, res)
        return res

    async def file_check(self, sha256: str) -> dict:
        from .. import filescan
        h = (sha256 or "").strip().lower()
        if not filescan.HASH_RE.match(h):
            raise ProviderError(400, "Send the file's SHA-256 fingerprint (64 letters and numbers).")
        reps = [await self.hash_check(h)]
        if self.key("MALWAREBAZAAR_KEY") and len(h) == 64:
            reps.append(await asyncio.to_thread(filescan.malwarebazaar_reputation, h, 6.0))
        rep = filescan.combine_reputation(*reps)
        if rep is None:
            raise ProviderError(503, "File checks aren't switched on for this Guardian yet (the owner adds a "
                                     "MetaDefender key in Quick setup).")
        verdict = "danger" if rep["known_bad"] else "caution" if rep["suspicious"] else "safe"
        advice = {"danger": "This exact file is known malware. Delete it and don't open it.",
                  "caution": "A few virus scanners flagged this file. Only keep it if you know exactly where it came from.",
                  "safe": "No virus scanner knows this file as harmful. That's good, but brand-new malware isn't known yet: "
                          "only open files you expected."}[verdict]
        return {"sha256": h, **rep, "verdict": verdict, "advice": advice}

    # ---- 5. aliases
    @property
    def fernet(self):
        if self._fernet is None:
            from .mailbox import load_fernet
            self._fernet = load_fernet(self.data_dir, KEY_FILE)
        return self._fernet

    def providers(self) -> dict:
        e = self.enrichers()
        out = {"simplelogin": e["simplelogin"], "addy": e["addy"]}
        for name, p in self.alias_providers.items():
            try:
                out[name] = bool(p.available())
            except Exception:  # noqa: BLE001
                out[name] = False
        return out

    def register_alias_provider(self, name: str, provider: Any) -> None:
        self.alias_providers[str(name)] = provider

    async def _provider_call(self, provider: str, op: str, **kw) -> dict:
        try:
            if provider in self.alias_providers:
                p = self.alias_providers[provider]
                if op == "create":
                    return await call(p.create, **kw)
                if op == "enable":
                    return await call(p.enable, kw["pid"], kw["on"])
                if op == "delete":
                    return await call(p.delete, kw["pid"])
                raise ValueError(op)
            if provider == "simplelogin":
                return await self._simplelogin(op, **kw)
            return await self._addy(op, **kw)
        except httpx.HTTPError:
            raise ProviderError(502, "Couldn't reach the alias service. Try again in a minute.") from None
        except ValueError:
            raise ProviderError(502, "The alias service gave an answer Guardian didn't understand.") from None

    @staticmethod
    def _raise_for(r: httpx.Response, name: str) -> None:
        if r.status_code in (401, 403):
            raise ProviderError(502, f"The {name} key was refused. The owner can check it in Quick setup.")
        if r.status_code == 429:
            raise ProviderError(429, f"{name} is busy. Try again in a few minutes.")
        if r.status_code == 404:
            raise ProviderError(404, f"{name} doesn't know that alias any more.")
        if r.status_code >= 400:
            raise ProviderError(502, f"{name} couldn't do that right now (it may be the account's alias limit).")

    async def _simplelogin(self, op: str, **kw) -> dict:
        base = (self.key("SIMPLELOGIN_URL") or SIMPLELOGIN_BASE).rstrip("/")
        h = {"Authentication": self.key("SIMPLELOGIN_KEY")}
        if op == "create":
            params = {"mode": "word"}
            host = kw.get("hostname")
            if host:
                params["hostname"] = host
            r = await self._req("POST", f"{base}/api/alias/random/new", headers=h, params=params,
                                json={"note": f"Made by Guardian for {kw['site']}"})
            self._raise_for(r, "SimpleLogin")
            d = r.json()
            return {"provider_id": str(d["id"]), "email": str(d["email"]), "enabled": bool(d.get("enabled", True))}
        pid = quote(str(kw["pid"]), safe="")
        if op == "enable":
            r = await self._req("GET", f"{base}/api/aliases/{pid}", headers=h)
            self._raise_for(r, "SimpleLogin")
            if bool(r.json().get("enabled")) != bool(kw["on"]):
                t = await self._req("POST", f"{base}/api/aliases/{pid}/toggle", headers=h)
                self._raise_for(t, "SimpleLogin")
                return {"enabled": bool(t.json().get("enabled"))}
            return {"enabled": bool(kw["on"])}
        if op == "delete":
            r = await self._req("DELETE", f"{base}/api/aliases/{pid}", headers=h)
            if r.status_code != 404:
                self._raise_for(r, "SimpleLogin")
            return {"deleted": True}
        raise ValueError(op)

    async def _addy(self, op: str, **kw) -> dict:
        base = (self.key("ADDY_URL") or ADDY_BASE).rstrip("/")
        h = {"Authorization": f"Bearer {self.key('ADDY_KEY')}", "Accept": "application/json",
             "X-Requested-With": "XMLHttpRequest"}
        if op == "create":
            r = await self._req("POST", f"{base}/api/v1/aliases", headers=h,
                                json={"domain": self.key("ADDY_DOMAIN") or ADDY_DEFAULT_DOMAIN,
                                      "description": f"Made by Guardian for {kw['site']}", "format": "random_words"})
            self._raise_for(r, "addy.io")
            d = (r.json() or {}).get("data") or {}
            return {"provider_id": str(d["id"]), "email": str(d["email"]), "enabled": bool(d.get("active", True))}
        pid = quote(str(kw["pid"]), safe="")
        if op == "enable":
            if kw["on"]:
                r = await self._req("POST", f"{base}/api/v1/active-aliases", headers=h, json={"id": str(kw["pid"])})
            else:
                r = await self._req("DELETE", f"{base}/api/v1/active-aliases/{pid}", headers=h)
            self._raise_for(r, "addy.io")
            return {"enabled": bool(kw["on"])}
        if op == "delete":
            r = await self._req("DELETE", f"{base}/api/v1/aliases/{pid}", headers=h)
            if r.status_code != 404:
                self._raise_for(r, "addy.io")
            return {"deleted": True}
        raise ValueError(op)

    def _alias_row(self, member: str, aid: int) -> dict:
        rows = self.store.q("SELECT * FROM shield_aliases WHERE id=? AND member=?", (aid, member))
        if not rows:
            raise ProviderError(404, "No such alias")
        return dict(rows[0])

    def _exposed(self, member: str, alias: str) -> list[dict]:
        """Open My-exposure breach/paste findings for this alias, if the member is watching it there."""
        try:
            from . import exposure as ex
            if not (self.data_dir / ex.KEY_FILE).exists():
                return []
            vh = ex.Vault(self.data_dir).h("email", alias.lower())
            rows = self.store.q(
                "SELECT f.title, f.kind, f.found_ts FROM exposure_findings f JOIN exposure_identifiers i "
                "ON i.id=f.identifier_id WHERE i.member=? AND i.value_hash=? AND f.kind IN ('breach','paste') "
                "AND f.status IN ('open','fixing')", (member, vh))
            return [{"title": r["title"], "kind": r["kind"], "found_ts": r["found_ts"]} for r in rows]
        except Exception:  # noqa: BLE001 - My exposure is optional
            return []

    def _view(self, row: dict, with_exposure: bool = True) -> dict:
        try:
            alias = self.fernet.decrypt(row["alias_enc"]).decode()
        except Exception:  # noqa: BLE001
            alias = None
        exposed = self._exposed(row["member"], alias) if (alias and with_exposure) else []
        out = {"id": row["id"], "provider": row["provider"], "alias": alias, "site": row["site"],
               "enabled": bool(row["enabled"]), "created": row["created"], "off_reason": row["off_reason"],
               "exposed": exposed, "suggest_off": bool(exposed) and bool(row["enabled"])}
        if out["suggest_off"]:
            out["suggestion"] = (f"This alias showed up in a data leak ({exposed[0]['title']}). Turn it off and make a "
                                 f"new one for {row['site']}.")
        return out

    def list_aliases(self, member: str) -> list[dict]:
        rows = self.store.q("SELECT * FROM shield_aliases WHERE member=? ORDER BY created DESC, id DESC", (member,))
        return [self._view(dict(r)) for r in rows]

    async def create_alias(self, member: str, site: str, provider: str | None = None, extra: dict | None = None) -> dict:
        site = _flat(site)[:80]
        if not site:
            raise ProviderError(400, "Type the name or web address of the site this alias is for")
        avail = [p for p, on in self.providers().items() if on]
        if not avail:
            raise ProviderError(503, "Email aliases aren't switched on yet (the owner adds a SimpleLogin or addy.io key in Quick setup).")
        provider = (provider or avail[0]).lower()
        if provider not in PROVIDERS and provider not in self.alias_providers:
            raise ProviderError(400, "Choose " + " or ".join([*PROVIDERS, *self.alias_providers]))
        if provider not in avail:
            name = getattr(self.alias_providers.get(provider), "label", None) or (
                "SimpleLogin" if provider == "simplelogin" else "addy.io")
            raise ProviderError(503, f"{name} isn't set up on this Guardian.")
        hostname = None
        guess = site.lower().removeprefix("https://").removeprefix("http://").split("/")[0]
        if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", guess):
            hostname = guess
        kw = {"member": member, **(extra or {})} if provider in self.alias_providers else {}
        made = await self._provider_call(provider, "create", site=site, hostname=hostname, **kw)
        now = int(self.now())
        aid = self.store.x("INSERT INTO shield_aliases(member,provider,provider_id,alias_enc,site,enabled,created,updated) "
                           "VALUES(?,?,?,?,?,?,?,?)", (member, provider, made["provider_id"],
                                                       self.fernet.encrypt(made["email"].encode()), site,
                                                       1 if made["enabled"] else 0, now, now))
        return self._view(self._alias_row(member, aid), with_exposure=False)

    async def set_alias(self, member: str, aid: int, on: bool, reason: str | None = None) -> dict:
        row = self._alias_row(member, aid)
        res = await self._provider_call(row["provider"], "enable", pid=row["provider_id"], on=on)
        self.store.x("UPDATE shield_aliases SET enabled=?, updated=?, off_reason=? WHERE id=?",
                     (1 if res["enabled"] else 0, int(self.now()), None if res["enabled"] else (_flat(reason)[:40] or None), aid))
        return self._view(self._alias_row(member, aid))

    async def delete_alias(self, member: str, aid: int) -> dict:
        row = self._alias_row(member, aid)
        await self._provider_call(row["provider"], "delete", pid=row["provider_id"])
        self.store.x("DELETE FROM shield_aliases WHERE id=?", (aid,))
        return {"deleted": True, "id": aid}

    # ---- ledger (builder A's identity action ledger, when the integrator supplies it)
    async def ledger(self, member: str, action: str, target: str, status: str, presence: bool) -> None:
        fn = self.deps.get("identity_ledger")
        if not fn:
            return
        try:
            await call(fn, member=member, actor="human", action=action, target=target, status=status,
                       presence=presence, detail=None)
        except Exception:  # noqa: BLE001 - the ledger must never break the action itself
            log.exception("identity ledger write failed")


# ====================================================================== catalog
_catalog_cache: dict | None = None


def catalog() -> dict:
    global _catalog_cache
    if _catalog_cache is None:
        _catalog_cache = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
    return _catalog_cache


def tools_of(kind: str) -> list[dict]:
    return [t for t in catalog()["tools"] if t.get("kind") == kind]


def summary(store, household: str) -> dict:
    try:
        r = store.q("SELECT COUNT(*) n, SUM(CASE WHEN enabled=0 THEN 1 ELSE 0 END) off FROM shield_aliases")[0]
        return {"aliases": int(r["n"] or 0), "aliases_off": int(r["off"] or 0)}
    except Exception:  # noqa: BLE001
        return {"aliases": 0, "aliases_off": 0}


# ====================================================================== presence (builder A's step-up)
def _presence_factory(deps: dict):
    fn = deps.get("require_presence")
    if fn is None:
        try:
            from . import identity  # noqa: PLC0415 - lazy on purpose: identity.py is optional (builder A)
            fn = getattr(identity, "require_presence", None)
        except Exception:  # noqa: BLE001
            fn = None
    return fn if callable(fn) else None


def _err(e: ProviderError) -> JSONResponse:
    return JSONResponse({"message": e.message, "detail": e.message}, status_code=e.status)


# ====================================================================== routes
def mount(r, deps: dict) -> Shield:
    store, device_auth, require_auth = deps["store"], deps["device_auth"], deps["require_auth"]
    sh = Shield(store, deps)
    deps["shield"] = sh                                  # for the advisor's actions (module C)
    either = device_or_admin(device_auth, require_auth)

    # extra signals for the link checker and the download guard
    chk = deps.get("checker")
    if chk is not None and hasattr(chk, "link_signals"):
        chk.link_signals += [sh.wayback_signal, sh.checkphish_signal]
    deps["download_hash_check"] = sh.hash_check

    factory = _presence_factory(deps)
    presence_deps: dict[str, list] = {}
    for action in ("alias_create", "alias_delete"):
        dep = None
        if factory is not None:
            try:
                dep = factory(action)
            except Exception:  # noqa: BLE001
                log.exception("identity.require_presence(%s) failed; alias route runs without step-up", action)
                dep = None
        presence_deps[action] = [Depends(dep)] if callable(dep) else []
    sh.presence_available = all(presence_deps.values())
    if not sh.presence_available:
        log.warning("identity.require_presence is not available: alias create/delete run without a presence token")

    def _log(device: str, feature: str, v: dict) -> None:
        try:
            store.log_check(device, feature, {"score": v.get("score", 0), "level": v.get("level"),
                                              "category": v.get("category")})
        except Exception:  # noqa: BLE001
            pass

    @r.post("/api/f/shield/headers")
    async def headers(body: dict = Body(...), device: str = Depends(device_auth)):
        raw = body.get("raw")
        if not isinstance(raw, str) or not raw.strip():
            raise HTTPException(400, "Paste the email's headers (\"Show original\") or share the .eml file")
        if len(raw.encode("utf-8", "ignore")) > MAX_RAW:
            raise HTTPException(413, "That's too long. Paste only the headers (the part before the message text).")
        try:
            v = sh.headers(raw)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        _log(device, "shield_headers", v)
        v.pop("hard", None)
        return v

    @r.post("/api/f/shield/number")
    async def number(body: dict = Body(...), device: str = Depends(device_auth)):
        num = _flat(body.get("number"))[:40]
        if not num or sum(c.isdigit() for c in num) < 3:
            raise HTTPException(400, "Type the phone number that called or texted you")
        v = await sh.number(num, _flat(body.get("claim"))[:30] or None, _flat(body.get("said"))[:500] or None,
                            str(body.get("region") or "US").upper()[:2])
        _log(device, "shield_number", v)
        return v

    @r.post("/api/f/shield/identify")
    async def ident(body: dict = Body(...), device: str = Depends(device_auth)):
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise HTTPException(400, "Paste the text or code you want to know about")
        v = identify(text)
        _log(device, "shield_identify", {"score": 0, "level": v["top"] or "unknown", "category": "identify"})
        return v

    @r.post("/api/f/shield/site-history")
    async def site_history(body: dict = Body(...), device: str = Depends(device_auth)):
        try:
            h = await sh.site_history(str(body.get("url") or ""))
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        pts, reasons = sh.history_points(h)
        out = {k: v for k, v in h.items() if k != "known"}
        out.update({"score": pts, "reasons": reasons})
        return out

    @r.post("/api/f/shield/lookat", status_code=202)
    async def lookat(body: dict = Body(...), device: str = Depends(device_auth)):
        try:
            return await sh.lookat_submit(device, str(body.get("url") or ""))
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except ProviderError as e:
            return _err(e)

    @r.get("/api/f/shield/lookat/{scan_id}")
    async def lookat_result(scan_id: str, device: str = Depends(device_auth)):
        try:
            return await sh.lookat_result(device, scan_id)
        except ProviderError as e:
            return _err(e)

    @r.post("/api/f/shield/file")
    async def file_check(body: dict = Body(...), device: str = Depends(device_auth)):
        try:
            return await sh.file_check(str(body.get("sha256") or ""))
        except ProviderError as e:
            return _err(e)

    @r.get("/api/f/shield/aliases")
    async def aliases(device: str = Depends(device_auth)):
        return {"providers": sh.providers(), "presence_required": sh.presence_available,
                "aliases": sh.list_aliases(device)}

    @r.post("/api/f/shield/aliases", status_code=201, dependencies=presence_deps["alias_create"])
    async def alias_create(body: dict = Body(...), device: str = Depends(device_auth)):
        try:
            a = await sh.create_alias(device, str(body.get("site") or ""), body.get("provider"))
        except ProviderError as e:
            return _err(e)
        await sh.ledger(device, "create_alias", a["site"], "done", sh.presence_available)
        return {"alias": a}

    @r.post("/api/f/shield/aliases/{aid}")
    async def alias_toggle(aid: int, body: dict = Body(...), device: str = Depends(device_auth)):
        if not isinstance(body.get("enabled"), bool):
            raise HTTPException(400, "Say enabled: true or false")
        try:
            a = await sh.set_alias(device, aid, body["enabled"], body.get("reason"))
        except ProviderError as e:
            return _err(e)
        await sh.ledger(device, "enable_alias" if body["enabled"] else "disable_alias", a["site"], "done", False)
        return {"alias": a}

    @r.delete("/api/f/shield/aliases/{aid}", dependencies=presence_deps["alias_delete"])
    async def alias_delete(aid: int, device: str = Depends(device_auth)):
        try:
            site = sh._alias_row(device, aid)["site"]
            out = await sh.delete_alias(device, aid)
        except ProviderError as e:
            return _err(e)
        await sh.ledger(device, "delete_alias", site, "done", sh.presence_available)
        return out

    @r.get("/api/f/shield/image")
    async def image(device: str = Depends(device_auth)):
        return {"tools": tools_of("image"),
                "steps": ["Save the photo someone sent you to your phone.",
                          "Open one of these sites and upload the photo yourself.",
                          "If the same face shows up under a different name, or on a stock-photo site, the profile is fake."],
                "safety": "Guardian never uploads your photos anywhere. Don't upload pictures of children or ID documents."}

    @r.get("/api/f/shield/canary")
    async def canary(device: str = Depends(device_auth)):
        return {"tools": tools_of("canary"),
                "steps": ["A canary tripwire is a fake file that emails you the moment anyone opens it.",
                          "Use your own email address for the alert, nobody else's.",
                          "Put it where a scammer or thief would look: your Documents folder or your email drafts."],
                "safety": "Only put tripwires on your own computer and accounts."}

    @r.get("/api/f/shield/catalog")
    async def get_catalog(_: str | None = Depends(either)):
        c = catalog()
        return {"tools": c["tools"], "excluded": c["excluded"], "wont_do": c["wont_do"]}

    @r.get("/api/f/shield/status")
    async def status(_: str | None = Depends(either)):
        return {"enrichers": sh.enrichers(), "presence": sh.presence_available,
                "phonenumbers": phonenumbers is not None, "geo": sh.geo is not None}

    sh.routes = ["/api/f/shield/headers", "/api/f/shield/number", "/api/f/shield/identify",
                 "/api/f/shield/site-history", "/api/f/shield/lookat", "/api/f/shield/lookat/{scan_id}",
                 "/api/f/shield/file", "/api/f/shield/aliases", "/api/f/shield/aliases/{id}",
                 "/api/f/shield/image", "/api/f/shield/canary", "/api/f/shield/catalog", "/api/f/shield/status"]
    return sh
