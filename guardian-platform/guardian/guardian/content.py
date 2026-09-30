"""Fetch a site's front page (without running its scripts) and look for scam signatures."""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import httpx

from . import domains
from .heuristics import ALL_OFFICIAL

MAX_BYTES = 512 * 1024
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/128.0 Safari/537.36")

REMOTE_TOOLS = ["anydesk", "teamviewer", "screenconnect", "connectwise control", "ultraviewer", "supremo",
                "rustdesk", "logmein", "gotoassist", "splashtop", "zoho assist", "remotepc", "aeroadmin",
                "ammyy", "quick assist", "quickassist", "getscreen", "showmypc", "fixme.it"]
SCAREWARE = ["computer has been locked", "pc has been locked", "do not close this window",
             "do not restart your computer", "do not shut down", "virus detected", "viruses detected",
             "trojan", "spyware", "system is infected", "call microsoft", "call apple", "call windows",
             "windows defender", "access to this pc has been blocked", "error code", "security alert",
             "has been compromised", "immediate action", "toll free", "toll-free", "contact support",
             "firewall", "unauthorized access", "suspicious activity detected", "your ip address",
             "banking information", "identity theft"]
PAYMENT = ["gift card", "google play card", "apple gift card", "itunes card", "steam card", "bitcoin atm",
           "crypto atm", "send bitcoin", "wire transfer", "western union", "moneygram", "overpaid",
           "overpayment", "refund amount", "refund department", "pay with crypto", "usdt"]
LOCK_JS = ["requestfullscreen", "webkitrequestfullscreen", "keyboard.lock", "oncontextmenu",
           "onbeforeunload", "pointerlock", "audio.play", "speechsynthesis", "history.pushstate"]
SENSITIVE_INPUTS = ["ssn", "social security", "cvv", "cvc", "card number", "cardnumber", "routing",
                    "account number", "pin"]
PHONE_RE = re.compile(r"(?:\+?1[\s.\-]?)?\(?\b[2-9]\d{2}\)?[\s.\-]\d{3}[\s.\-]\d{4}\b")
DOWNLOAD_EXT = (".exe", ".msi", ".scr", ".bat", ".cmd", ".ps1", ".dmg", ".pkg", ".apk")


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.text: list[str] = []
        self.inputs: list[str] = []
        self.password_fields = 0
        self.links: list[str] = []
        self.tel_links = 0
        self.meta_refresh = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag in ("script", "style", "noscript", "template"):
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "input":
            kind = a.get("type", "text").lower()
            if kind == "password":
                self.password_fields += 1
            self.inputs.append(" ".join([a.get("name", ""), a.get("id", ""), a.get("placeholder", ""),
                                         a.get("autocomplete", "")]).lower())
        elif tag == "a" and a.get("href"):
            href = a["href"].strip()
            if href.lower().startswith("tel:"):
                self.tel_links += 1
            else:
                self.links.append(href)
        elif tag == "meta" and a.get("http-equiv", "").lower() == "refresh":
            self.meta_refresh = a.get("content", "")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "template") and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip:
            chunk = data.strip()
            if chunk:
                self.text.append(chunk)


@dataclass
class ContentResult:
    fetched: bool = False
    final_url: str = ""
    status: int = 0
    title: str = ""
    text_excerpt: str = ""
    score: int = 0
    category: str | None = None
    reasons: list[str] = field(default_factory=list)
    features: dict = field(default_factory=dict)
    error: str = ""


async def _public_only(host: str) -> bool:
    """Refuse to fetch anything that resolves to a private address (DNS rebinding / SSRF)."""
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    return bool(infos)


async def fetch(client: httpx.AsyncClient, host: str, timeout: float) -> tuple[str, str, int, str]:
    """Returns (html, final_url, status, error). Follows up to 4 redirects, checking each hop."""
    deadline = asyncio.get_running_loop().time() + timeout
    last_error = ""
    for scheme in ("https", "http"):
        url = f"{scheme}://{host}/"
        for _ in range(5):
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0.1:
                return "", url, 0, "timed out"
            target = urlparse(url).hostname or ""
            if not await _public_only(target):
                return "", url, 0, "points at a private address"
            try:
                async with client.stream("GET", url, timeout=remaining, follow_redirects=False,
                                         headers={"User-Agent": BROWSER_UA, "Accept": "text/html,*/*"}) as r:
                    if r.is_redirect and "location" in r.headers:
                        url = urljoin(url, r.headers["location"])
                        continue
                    body = b""
                    async for chunk in r.aiter_bytes():
                        body += chunk
                        if len(body) >= MAX_BYTES:
                            break
                    return body.decode(r.encoding or "utf-8", errors="replace"), url, r.status_code, ""
            except (httpx.HTTPError, OSError) as exc:
                last_error = type(exc).__name__
                break
    return "", f"https://{host}/", 0, last_error or "unreachable"


def _mentions_brand(text: str, registered: str) -> str | None:
    if registered in ALL_OFFICIAL:
        return None
    for brand in ("microsoft", "windows", "apple", "paypal", "amazon", "netflix", "google", "chase",
                  "wells fargo", "bank of america", "coinbase", "geek squad", "norton", "mcafee", "icloud"):
        # whole words only: "purchase" is not Chase and "pineapple" is not Apple
        if re.search(r"(?<![a-z0-9])" + re.escape(brand) + r"(?![a-z0-9])", text):
            return brand
    return None


def analyze_html(html: str, host: str, final_url: str = "") -> ContentResult:
    res = ContentResult(fetched=True, final_url=final_url)
    registered = domains.registered_domain(host)
    p = _PageParser()
    try:
        p.feed(html)
    except Exception:  # malformed markup should never crash the resolver
        pass
    raw = html.lower()
    text = " ".join(p.text)
    low = (p.title + " " + text).lower()
    res.title = p.title.strip()[:200]
    res.text_excerpt = text[:3000]

    scare = [s for s in SCAREWARE if s in low]
    pay = [s for s in PAYMENT if s in low]
    remote = [t for t in REMOTE_TOOLS if t in low or t.replace(" ", "") in raw]
    lock_js = [s for s in LOCK_JS if s in raw]
    phones = PHONE_RE.findall(low)
    brand = _mentions_brand(low, registered)
    sensitive = [s for s in SENSITIVE_INPUTS if any(s in i for i in p.inputs)]
    downloads = [l for l in p.links if urlparse(l).path.lower().endswith(DOWNLOAD_EXT)]
    remote_downloads = [l for l in downloads if any(t.replace(" ", "") in l.lower() for t in REMOTE_TOOLS)]

    final_reg = domains.registered_domain(urlparse(final_url).hostname or host) if final_url else registered
    res.features = {
        "title": res.title, "scareware_phrases": scare[:8], "payment_phrases": pay[:6],
        "remote_tools": remote[:5], "browser_lock_scripts": lock_js[:6], "phone_numbers": len(phones),
        "tel_links": p.tel_links, "password_fields": p.password_fields, "sensitive_inputs": sensitive[:5],
        "brand_mentioned": brand, "downloads": [urlparse(d).path[-60:] for d in downloads[:5]],
        "redirected_to_other_site": final_reg != registered,
    }

    def add(points, reason, category=None):
        res.score += points
        res.reasons.append(reason)
        rank = {"suspicious": 1, "impersonation": 2, "fake_support": 3, "payment_scam": 4,
                "credential_harvest": 4, "remote_access": 5}
        if category and (res.category is None or rank[category] > rank.get(res.category, 0)):
            res.category = category

    if len(scare) >= 2:
        add(40, "Shows fake virus or 'computer locked' warnings", "fake_support")
    elif scare:
        add(15, "Uses alarming security language")
    if (phones or p.tel_links) and (scare or brand):
        add(20, "Pushes you to call a phone number for help", "fake_support")
    if len(lock_js) >= 2:
        add(25, "Tries to take over the browser so it's hard to close", "fake_support")
    if remote_downloads:
        add(45, "Offers a download of remote-control software from an unofficial site", "remote_access")
    elif remote and (scare or brand or phones):
        add(35, "Asks you to install remote-control software", "remote_access")
    if p.password_fields and brand:
        add(40, f"Asks for a password while claiming to be {brand.title()}", "credential_harvest")
    elif p.password_fields:
        add(8, "Asks for a password")
    if sensitive:
        add(25, "Asks for card, bank or Social Security details", "credential_harvest")
    if len(pay) >= 2:
        add(35, "Asks for payment by gift card, crypto or wire transfer", "payment_scam")
    elif pay:
        add(10, "Mentions gift card, crypto or wire payment")
    if downloads and not remote_downloads and (scare or brand):
        add(20, "Pushes a program download", "fake_support")
    return res


async def inspect(client: httpx.AsyncClient, host: str, timeout: float) -> ContentResult:
    html, final_url, status, error = await fetch(client, host, timeout)
    if not html:
        return ContentResult(fetched=False, final_url=final_url, status=status, error=error)
    res = analyze_html(html, host, final_url)
    res.status = status
    return res
