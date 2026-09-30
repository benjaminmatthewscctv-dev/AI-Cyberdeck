"""URL-only phishing signals — everything that can be judged before (or without) fetching a page.

Phishing pages die within hours, so the signals that survive are the ones in the address itself
and in public registries: domain age (RDAP), certificate age (CT logs), brand-plus-junk naming,
look-alike characters, free hosting, and URL structure tricks.

Two layers:
    url_signals(url, age_days=None, cert_age_days=None) -> list[Signal]   pure, offline, < 1 ms
    enrich(client, url) -> {"age_days": int|None, "cert_age_days": int|None}  network, cached

The corpus harness scores each signal separately so you can see which ones earn their keep.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import unquote, urlsplit

import httpx

from .. import domains
from ..heuristics import (ALL_OFFICIAL, BRANDS, HOMOGLYPHS, LURE_WORDS, SUSPICIOUS_TLDS, TOKEN_SPLIT,
                          _deconfuse)
from ..rdap import age_points, domain_age_days

# Hosts where anyone can publish under a trusted-looking parent. A bank never lives here.
FREE_HOSTS = {
    "weebly.com", "weeblysite.com", "wixsite.com", "wix.com", "github.io", "netlify.app", "vercel.app",
    "pages.dev", "web.app", "firebaseapp.com", "glitch.me", "repl.co", "replit.app", "000webhostapp.com",
    "blogspot.com", "wordpress.com", "duckdns.org", "ngrok.io", "ngrok-free.app", "trycloudflare.com",
    "workers.dev", "r2.dev", "ipfs.io", "dweb.link", "surge.sh", "herokuapp.com", "azurewebsites.net",
    "godaddysites.com", "mystrikingly.com", "carrd.co", "webflow.io", "square.site", "yolasite.com",
    "canva.site", "my.canva.site", "notion.site", "tumblr.com", "jimdosite.com",
    "site123.me", "webnode.page", "ucoz.net", "hostingerapp.com", "onrender.com", "fly.dev", "koyeb.app",
    "cyclic.app", "deno.dev", "vercel.app", "amplifyapp.com", "cloudfront.net", "s3.amazonaws.com",
    "blob.core.windows.net", "storage.googleapis.com", "web.core.windows.net", "sharepoint.com",
    "forms.office.com", "docs.google.com", "sites.google.com", "linktr.ee", "bio.link",
}
SHORTENERS = {"bit.ly", "t.co", "tinyurl.com", "is.gd", "cutt.ly", "rb.gy", "shorturl.at", "t.ly", "ow.ly",
              "buff.ly", "rebrand.ly", "tiny.cc", "lnkd.in", "qrco.de", "s.id", "short.io"}
BANK_WORDS = {"bank", "banking", "creditunion", "credit", "union", "fcu", "cu", "mortgage", "loan", "wire"}
PATH_LURES = {"login", "signin", "sign-in", "verify", "verification", "secure", "update", "account",
              "confirm", "unlock", "billing", "invoice", "refund", "recover", "auth", "wallet", "claim"}
BROWSER_PARENTS = {"chrome", "msedge", "firefox", "brave", "opera", "safari"}


def _decode_label(label: str) -> str:
    """Punycode label -> unicode -> Latin look-alikes folded, so xn--pypal-4ve becomes 'paypal'."""
    if label.startswith("xn--"):
        try:
            label = label.encode("ascii").decode("idna")
        except Exception:
            return label
    return label.translate(HOMOGLYPHS)


@dataclass(frozen=True)
class Signal:
    name: str
    points: int
    reason: str


@dataclass
class ParsedURL:
    raw: str
    scheme: str
    userinfo: str
    host: str
    port: int | None
    path: str
    query: str
    registered: str
    labels: list[str]          # host split on dots, lowercase
    tokens: list[str]          # host split on . - _

    @property
    def sub_labels(self) -> list[str]:
        reg_n = len(self.registered.split(".")) if self.registered else 0
        return self.labels[:-reg_n] if reg_n else self.labels


def parse(url: str) -> ParsedURL:
    raw = url.strip()
    if "://" not in raw:
        raw = "http://" + raw
    parts = urlsplit(raw)
    netloc = parts.netloc
    userinfo = ""
    if "@" in netloc:
        userinfo, netloc = netloc.rsplit("@", 1)
    host = netloc
    port: int | None = None
    if host.startswith("["):
        host = host.split("]")[0].lstrip("[")
    elif ":" in host:
        h, _, p = host.rpartition(":")
        if p.isdigit():
            host, port = h, int(p)
    host = domains.normalize(host)
    registered = domains.registered_domain(host) if host and not domains.is_ip(host) else host
    labels = host.split(".") if host else []
    decoded = ".".join(_decode_label(l) for l in labels)
    tokens = [t for t in TOKEN_SPLIT.split(decoded) if t]
    return ParsedURL(raw, parts.scheme.lower(), userinfo, host, port, parts.path or "/", parts.query,
                     registered, labels, tokens)


def _brand_hits(tokens: list[str]) -> list[tuple[str, bool]]:
    """(brand, exact) for every brand name found inside the hostname tokens, after de-confusing digits
    and folding look-alike characters. Short brands (irs, att) only count as whole tokens."""
    hits = []
    for tok in tokens:
        plain = _deconfuse(tok)
        for brand in BRANDS:
            if plain == brand:
                hits.append((brand, tok == brand))
            elif len(brand) >= 4 and brand in plain:
                hits.append((brand, False))
    return hits


# ---------------------------------------------------------------- offline signals
def url_signals(url: str, *, age_days: int | None = None, cert_age_days: int | None = None) -> list[Signal]:
    p = parse(url)
    out: list[Signal] = []
    if not p.host:
        return out
    host_official = p.registered in ALL_OFFICIAL
    lower_path = unquote(p.path + "?" + p.query).lower()
    path_words = set(re.split(r"[^a-z0-9]+", lower_path))

    if domains.is_ip(p.host):
        out.append(Signal("ip_literal", 30, "Address is a bare IP number instead of a name"))
    if p.userinfo:
        out.append(Signal("userinfo", 40, "Address hides the real site after an @ sign"))
    if p.port and p.port not in (80, 443):
        out.append(Signal("odd_port", 12, f"Uses unusual port {p.port}"))

    if any(l.startswith("xn--") for l in p.labels):
        out.append(Signal("punycode", 30, "Name uses international characters that can imitate letters"))
    if any(c != c.translate(HOMOGLYPHS) for c in p.host) or any(ord(c) > 127 for c in p.host):
        out.append(Signal("homoglyph", 35, "Name contains look-alike letters from another alphabet"))

    # brand + junk
    hits = _brand_hits(p.tokens)
    if hits and not host_official:
        brand = hits[0][0]
        official = sorted(BRANDS[brand])[0]
        in_sub = any(brand in _deconfuse(l) for l in p.sub_labels)
        if in_sub and not any(brand in _deconfuse(l) for l in p.registered.split(".")):
            out.append(Signal("brand_in_subdomain", 55,
                              f"'{brand}' is only in the front part; the real site is {p.registered}"))
        else:
            out.append(Signal("brand_junk", 40, f"Uses the '{brand}' name but is not {official}"))
        if not hits[0][1]:
            out.append(Signal("brand_confusable", 15, f"'{brand}' is spelled with swapped characters"))

    lures = [t for t in p.tokens if t in LURE_WORDS]
    if lures and not host_official:
        out.append(Signal("lure_words", min(24, 8 * len(lures)), "Name uses pressure words: " + ", ".join(lures[:3])))
    if any(t in BANK_WORDS for t in p.tokens) and not host_official and p.registered.split(".")[-1] not in ("gov",):
        out.append(Signal("bank_word", 10, "Name claims to be a bank or credit union"))

    reg_label = p.registered.split(".")[0] if p.registered else ""
    hy = reg_label.count("-")
    if hy >= 3:
        out.append(Signal("hyphens", 15, "Name is stitched together with many hyphens"))
    elif hy == 2:
        out.append(Signal("hyphens", 8, "Name is stitched together with hyphens"))
    if len(p.sub_labels) >= 3:
        out.append(Signal("subdomain_depth", 15, "Address has an unusually long chain of sub-names"))
    if len(reg_label) >= 25:
        out.append(Signal("long_label", 8, "Name is unusually long"))
    digits = sum(c.isdigit() for c in reg_label)
    if digits >= 4 and len(reg_label) > 6:
        out.append(Signal("digit_heavy", 8, "Name is padded with numbers"))

    tld = p.registered.rsplit(".", 1)[-1] if "." in p.registered else ""
    if tld in SUSPICIOUS_TLDS:
        out.append(Signal("suspicious_tld", 15, f"Ends in .{tld}, an ending heavily used by throwaway sites"))

    suffixes = {".".join(p.labels[i:]) for i in range(len(p.labels))}
    on_free = bool(suffixes & FREE_HOSTS)
    if on_free and (not host_official or hits or (path_words & PATH_LURES)):
        pts = 25 if (hits or lures) else 10
        out.append(Signal("free_hosting", pts, "Hosted on a free page builder or file share, not a company's own site"))
    if p.registered in SHORTENERS:
        out.append(Signal("shortener", 12, "Shortened link hides the real destination"))

    if not host_official:
        plures = path_words & PATH_LURES
        if plures:
            out.append(Signal("path_lure", 10, "Page path asks you to " + ", ".join(sorted(plures)[:2])))
        path_brands = [b for b in BRANDS if len(b) >= 5 and b in lower_path]
        if path_brands and not hits:
            out.append(Signal("brand_in_path", 20, f"Mentions '{path_brands[0]}' in the page path but is not that company"))
    if len(p.raw) > 200:
        out.append(Signal("long_url", 15, "Address is extremely long"))
    elif len(p.raw) > 100:
        out.append(Signal("long_url", 8, "Address is very long"))
    if p.raw.count("%") >= 5:
        out.append(Signal("encoded", 8, "Address is stuffed with encoded characters"))
    if p.scheme == "http" and (hits or lures):
        out.append(Signal("no_https", 10, "Sign-in style page without HTTPS"))

    # online enrichment (passed in so the function stays pure)
    pts, reason = age_points(age_days)
    if pts:
        out.append(Signal("domain_age", pts, reason or "Domain is new"))
    if cert_age_days is not None:
        if cert_age_days < 3:
            out.append(Signal("cert_age", 30, "Its security certificate was issued in the last few days"))
        elif cert_age_days < 30:
            out.append(Signal("cert_age", 15, "Its security certificate is less than a month old"))
    return out


def score(signals: list[Signal]) -> int:
    return max(0, min(100, sum(s.points for s in signals)))


# ---------------------------------------------------------------- online enrichment
_cert_cache: dict[str, tuple[float, int | None]] = {}
CERT_TTL = 24 * 3600


async def cert_age_days(client: httpx.AsyncClient, registered: str, timeout: float = 4.0) -> int | None:
    """Age of the oldest certificate crt.sh knows for the registered domain (certificate transparency)."""
    hit = _cert_cache.get(registered)
    if hit and hit[0] > time.time():
        return hit[1]
    age: int | None = None
    try:
        r = await client.get("https://crt.sh/", params={"q": registered, "output": "json"}, timeout=timeout)
        if r.status_code == 200:
            oldest = None
            for row in r.json():
                nb = row.get("not_before")
                if not nb:
                    continue
                dt = datetime.fromisoformat(nb.replace("Z", "")).replace(tzinfo=timezone.utc)
                if oldest is None or dt < oldest:
                    oldest = dt
            if oldest:
                age = max(0, (datetime.now(timezone.utc) - oldest).days)
    except (httpx.HTTPError, ValueError):
        return None
    _cert_cache[registered] = (time.time() + CERT_TTL, age)
    if len(_cert_cache) > 50_000:
        _cert_cache.clear()
    return age


async def enrich(client: httpx.AsyncClient, url: str) -> dict:
    p = parse(url)
    if not p.registered or domains.is_ip(p.host) or p.registered in ALL_OFFICIAL:
        return {"age_days": None, "cert_age_days": None}
    age = await domain_age_days(client, p.registered)
    cert = await cert_age_days(client, p.registered)
    return {"age_days": age, "cert_age_days": cert}


async def assess_url(client: httpx.AsyncClient | None, url: str, online: bool = True) -> dict:
    extra = await enrich(client, url) if (online and client is not None) else {"age_days": None, "cert_age_days": None}
    sigs = url_signals(url, **extra)
    return {"url": url, "score": score(sigs), "signals": [s.__dict__ for s in sigs], **extra}
