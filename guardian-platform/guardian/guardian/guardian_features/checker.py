"""'Is this legit?' — one entry point for anything a person is unsure about.

Accepts a pasted/shared message (SMS, email, DM, or OCR text from a screenshot),
a link, a phone number, or an email address. Kind is auto-detected.

Screenshots: the phone app runs on-device OCR and sends only the text, so images
never leave the phone. (The AI node can read images too: see vision.py.)

Links: a QR code or a short link (bit.ly, t.co, qrco.de ...) is followed to where it
really goes — at most 3 redirects, 4 seconds in all, headers only — and the FINAL
host is what gets scored. The reply says `expanded` when the link moved.

Extra link signals (Part 8): `Checker.link_signals` is a list of optional async callables `fn(url) -> dict | None`
({score, reasons, hard?, category?, extra?: {reply_key: value}}) that other modules register — the Identity Shield's
Wayback first-seen date and the owner's CheckPhish scan (shield_tools.py). They run together, inside one budget of
SIGNAL_BUDGET seconds per link; a slow or failing signal is simply left out. Each signal does its own caching.
"""
from __future__ import annotations

import asyncio
import inspect
import ipaddress
import re
import time
from urllib.parse import urljoin, urlparse

URL_RE = re.compile(r"\b((?:https?://|www\.)[^\s<>\"']+|[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|net|org|info|top|xyz|shop|live|click|icu|vip|cc|co|io|us|online|site|app|link|support)(?:/[^\s<>\"']*)?)", re.I)
EMAIL_RE = re.compile(r"^[^@\s]+@([^@\s]+\.[a-z]{2,})$", re.I)
PHONE_RE = re.compile(r"^\+?[\d\s().-]{7,20}$")

# (weight, label, regex) — tuned for the scams hitting US phones in 2025-26
TEXT_SIGNALS = [
    (30, "Asks for a verification or security code", r"\b(verification|security|one[- ]time|6[- ]digit)\s*code\b|\bsend (me )?(the|that) code\b"),
    (30, "Asks for payment by gift card", r"\bgift ?cards?\b|\b(apple|google play|steam|target|amazon) card\b"),
    (25, "Pushes a payment app or wire", r"\b(zelle|cash ?app|venmo|wire transfer|western union|moneygram|bitcoin|crypto|btc atm|bitcoin atm)\b"),
    (20, "Unpaid toll or traffic fine text", r"\b(unpaid|outstanding) (toll|tolls|fine)\b|\b(e-?zpass|sunpass|fastrak|toll services?)\b"),
    (18, "Package delivery problem", r"\b(usps|ups|fedex|dhl)\b.*\b(redeliver|address|held|failed|suspend)|\bpackage (is )?(on hold|held|undeliverable)"),
    (22, "Says your account is locked or suspended", r"\baccount (has been |is |was )?(locked|suspended|disabled|compromised|restricted)\b|\bunusual (sign[- ]in|activity)\b"),
    (20, "Creates urgency", r"\b(immediately|within 24 hours|within \d+ hours|act now|final notice|today only|urgent|right away)\b"),
    (25, "Threatens arrest or legal action", r"\b(arrest|warrant|lawsuit|legal action|police will|deport)\b"),
    (22, "Claims to be a government agency", r"\b(irs|social security|ssa|medicare|fbi|homeland security|treasury)\b"),
    (18, "Prize, refund or windfall", r"\b(you('ve| have)? won|winner|lottery|sweepstakes|refund (of|for) \$|claim your (prize|reward))\b"),
    (28, "Asks to install remote-control software", r"\b(anydesk|teamviewer|ultraviewer|rustdesk|logmein|screenconnect|quick ?assist)\b"),
    (16, "Easy-money job offer", r"\b(work from home|remote job|earn \$?\d+.{0,12}(a|per) (day|hour)|task(s)? (job|platform)|like videos for pay)\b"),
    (14, "Wrong-number opener", r"^\s*(hi|hello|hey)[,!. ]+(is this|are you) [a-z]+\b|\bsorry,? wrong number\b"),
    (20, "Keep this secret", r"\b(don'?t tell|keep (this|it) (between us|secret|confidential)|do not tell (your|the) bank)\b"),
    (22, "Family emergency, send money", r"\b(grandma|grandpa|mom|dad)\b.{0,60}\b(jail|bail|accident|hospital|lawyer)\b"),
    (15, "Asks you to reply or tap to stop", r"\breply (y|yes|stop)\b.*\b(link|activate|continue)\b"),
    # 2026 additions: wording seen in QR / screenshot phishing that the rules above missed
    (18, "Says your account was flagged or needs review", r"\baccount (has been |is |was )?(flagged|on hold|limited|under review|blocked)\b|\b(flagged|suspicious) (activity|transaction|login|sign[- ]in)\b"),
    (20, "Demands you verify before a deadline", r"\b(verify|confirm|validate|update|re-?activate)\b[^.\n]{0,40}\bwithin (\d+|one|two|twenty[- ]four) ?(hours?|hrs?|days?)\b|\bwithin (\d+|one|two|twenty[- ]four) ?(hours?|hrs?)\b[^.\n]{0,40}\b(verify|confirm|validate|update)\b"),
    (15, "Asks you to tap a link to confirm", r"\b(click|tap|press)\b[^.\n]{0,30}\b(confirm|verify|validate|update|re-?activate|unlock|reschedule|claim)\b"),
    (35, "Big-name sender on a free personal email account", r"\b(usps|ups|fedex|dhl|paypal|amazon|apple|chase|wells ?fargo|bank ?of ?america|citi|irs|medicare|netflix|microsoft|google|venmo|zelle|norton|mcafee|geek ?squad)[a-z0-9._-]*@(gmail|yahoo|outlook|hotmail|aol|icloud|proton|protonmail|gmx|mail)\.(com|me)\b"),
]
# The teen cue pack (#24): the scams aimed at 13-19 year olds. Tagged "teen" so they only count when the phone
# belongs to a teen or child (kids.cue_tags); an adult's "hiring immediately" email is not scored by these.
TEEN_CUES = [
    (22, "Job offer that is too easy or wants you to pay first", r"\b(hiring immediately|no experience (needed|necessary|required)|\$\s?\d{3,4}\s?(/|a |per )?(week|wk|day)\b.{0,30}\b(part[- ]time|easy|simple|flexible)|part[- ]time.{0,30}\$\s?\d{3,4}\s?(/|a |per )?(week|wk|day)|mystery shopper|secret shopper|personal assistant.{0,40}(work from home|remote))", "teen"),
    (35, "Asks you to deposit a check and send money back", r"\b(deposit (this|the|a) check|cash (this|the) check|send (back|us|me) the (rest|difference|remaining)|keep \$?\d+ (for yourself|as your (pay|fee)))\b", "teen"),
    (28, "Wants a deposit for an apartment before you have seen it", r"\b(apartment|room|rental|lease|sublet|studio)\b.{0,80}\b(deposit|first month|holding fee|application fee)\b.{0,80}\b(before|without|can'?t|cannot|unable to) (you )?(see|view|tour|visit|showing)|\b(deposit|holding fee)\b.{0,60}\b(out of (town|the country)|overseas|military|missionary)\b", "teen"),
    (28, "Crypto 'mentor', 'signals' or guaranteed trading profits", r"\b(crypto|bitcoin|forex|trading)\b.{0,40}\b(mentor|coach|signals?|guaranteed (profit|return)s?|double your|passive income)\b|\b(mentor|coach)\b.{0,40}\b(crypto|bitcoin|forex|trading)\b|\binvestment signals?\b|\bflip(ping)? (your )?\$?\d+\b", "teen"),
    (35, "Asks for a card or ID to 'verify your age'", r"\b(verify|confirm|prove) (your )?age\b.{0,60}\b(card|credit card|debit card|id|photo id|driver'?s licen[cs]e|passport)\b|\bage verification\b.{0,40}\b(card|payment|\$)", "teen"),
    (20, "Free followers, likes or verification badge", r"\b(free (followers|likes|views|subscribers|coins|nitro|robux|v-?bucks)|get verified (for free|today|now)|verification badge\b.{0,30}\b(free|\$|pay))", "teen"),
]
TEXT_SIGNALS += TEEN_CUES
HARD = {"Asks to install remote-control software", "Asks for a verification or security code",
        "A bank sending a link and asking for a code is never real"}
BANK_RE = re.compile(r"\b(bank|credit union|chase|wells ?fargo|bank ?of ?america|citi(bank)?|capital ?one|us ?bank|pnc|truist|td bank|regions|navy federal|usaa|fraud (team|department|dept))\b", re.I)
CODE_RE = re.compile(r"\b(verification|security|one[- ]time|6[- ]digit|access|pass)\s*code\b|\bsend (me )?(the|that|your) code\b|\bcode we (sent|texted)\b|\benter (the|your) code\b", re.I)

# Link shorteners the phone can't see through; any other host that answers 30x is followed too
SHORTENERS = {"bit.ly", "t.co", "tinyurl.com", "goo.gl", "cutt.ly", "rb.gy", "is.gd", "qrco.de", "ow.ly",
              "buff.ly", "tiny.cc", "shorturl.at", "t.ly", "rebrand.ly", "lnkd.in", "qr.io", "s.id", "v.gd",
              "bl.ink", "short.io", "clck.ru", "me-qr.com", "qr-code-generator.com"}
EXPAND_HOPS = 3
EXPAND_BUDGET = 4.0  # seconds for all hops together
SIGNAL_BUDGET = 3.0  # seconds for all extra link signals together (per link)

BRANDS = ["paypal", "amazon", "apple", "icloud", "chase", "wellsfargo", "bankofamerica", "citi",
          "usps", "fedex", "ups", "irs", "netflix", "microsoft", "google", "coinbase", "venmo",
          "zelle", "facebook", "meta", "walmart", "costco", "geeksquad", "norton", "mcafee"]
FREE_MAIL = {"gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "aol.com", "icloud.com",
             "proton.me", "protonmail.com", "gmx.com", "mail.com"}
# Caribbean/premium area codes behind "one-ring" callback scams
ONE_RING = {"809", "829", "849", "876", "473", "284", "649", "664", "767", "268", "441", "758", "784", "869"}


CHEAP_TLDS = {"top", "xyz", "icu", "click", "vip", "live", "shop", "online", "site", "cc", "cyou",
              "buzz", "rest", "sbs", "lol", "mom", "support", "link", "info"}


def score_link_host(url: str) -> dict:
    """Rules that need no lookup: brand name in someone else's domain, throwaway TLDs."""
    host = (urlparse(_norm(url)).hostname or "").lower()
    reasons, score = [], 0
    for b in BRANDS:
        if b in host.replace("-", "").replace(".", "") and not _is_brand_domain(host, b):
            reasons.append(f"Link uses the name {b.upper() if len(b) <= 4 else b.title()} but isn't their real website")
            score += 35
            break
    if host.rsplit(".", 1)[-1] in CHEAP_TLDS:
        reasons.append("Link ends in an unusual web address often used for scams")
        score += 15
    return {"score": score, "reasons": reasons, "hard": False, "category": "phishing" if score else "none"}


def level(score: int) -> str:
    return "scam_likely" if score >= 70 else "caution" if score >= 40 else "looks_ok"


ADVICE = {
    "scam_likely": "Don't reply, tap links, or pay. If it claims to be a company you use, contact them using the number on your card or their official app.",
    "caution": "Slow down. Check it another way before you act — call the company or person using a number you already have.",
    "looks_ok": "Nothing obvious stands out. If anyone asks for money, codes, or secrecy later, check again.",
    "looks_ok_flags": "Probably fine, but the points below are worth a second look before you act.",
}


def detect_kind(s: str) -> str:
    t = s.strip()
    if EMAIL_RE.match(t):
        return "email"
    if PHONE_RE.match(t) and sum(ch.isdigit() for ch in t) >= 7:
        return "phone"
    if " " not in t and URL_RE.fullmatch(t):
        return "url"
    return "text"


def _signal(sig) -> tuple[int, str, str, str | None]:
    """TEXT_SIGNALS rows are (weight, label, regex) or (weight, label, regex, tag). A tagged cue applies only when
    the caller passes that tag (the teen pack for a teen's or child's phone)."""
    return (sig[0], sig[1], sig[2], sig[3] if len(sig) > 3 else None)


def score_text(text: str, sender: str | None = None, tags: set | frozenset | None = None) -> dict:
    """Rules over a message body. `sender` (the From: line, if the app knows it) adds the spoof check.
    `tags` switches on cue packs for a kind of person ({"teen"} for a teen's or child's phone)."""
    t = text.lower()
    active = set(tags or ())
    hits = [(w, lab) for w, lab, rx, tag in map(_signal, TEXT_SIGNALS)
            if (tag is None or tag in active) and re.search(rx, t, re.I | re.M)]
    # a bank that sends a link AND wants a code: the two together are the whole account-takeover play
    if BANK_RE.search(t) and CODE_RE.search(t) and URL_RE.search(t):
        hits.append((25, "A bank sending a link and asking for a code is never real"))
    spoof = _sender_spoof(t, sender)
    if spoof:
        hits.append(spoof)
    score = sum(w for w, _ in hits)
    labels = [lab for _, lab in hits]
    if len(hits) >= 3:
        score += 10  # tactics stacked together are the real tell
    return {"score": min(100, score), "reasons": labels, "hard": any(l in HARD for l in labels),
            "category": _category(labels)}


def _sender_spoof(t: str, sender: str | None) -> tuple[int, str] | None:
    """'USPS' in the message but the sender is joe123@gmail.com (or a different company's domain)."""
    if not sender:
        return None
    m = EMAIL_RE.match(sender.strip())
    if not m:
        return None
    domain = m.group(1).lower()
    for b in BRANDS:
        if re.search(rf"\b{b}\b", t) and not _is_brand_domain(domain, b):
            name = b.upper() if len(b) <= 4 else b.title()
            if domain in FREE_MAIL:
                return (45, f"Says it's {name} but was sent from a personal email account")
            return (35, f"Says it's {name} but the sender's address is a different website")
    return None


def _category(labels: list[str]) -> str:
    order = [("remote-control", "tech_support"), ("gift card", "gift_card"), ("code", "account_takeover"),
             ("toll", "toll_smishing"), ("Package", "delivery_smishing"), ("government", "impersonation"),
             ("arrest", "impersonation"), ("Family emergency", "family_emergency"), ("job", "job_scam"),
             ("Prize", "prize"), ("payment app", "payment_scam"), ("locked", "account_takeover"),
             ("flagged", "account_takeover"), ("verify before", "phishing"), ("tap a link", "phishing"),
             ("personal email", "impersonation"), ("different website", "impersonation"),
             ("deposit a check", "job_scam"), ("too easy", "job_scam"), ("apartment", "rental_scam"),
             ("Crypto", "investment_scam"), ("verify your age", "phishing"), ("followers", "account_takeover")]
    for key, cat in order:
        if any(key.lower() in l.lower() for l in labels):
            return cat
    return "none" if not labels else "suspicious_message"


def score_email_address(addr: str) -> dict:
    m = EMAIL_RE.match(addr.strip())
    domain = m.group(1).lower() if m else ""
    local = addr.split("@")[0].lower()
    reasons, score, hard = [], 0, False
    for b in BRANDS:
        if b in local and domain in FREE_MAIL:
            reasons.append(f"Says it's {b.title()} but uses a free personal email account")
            score += 55
            break
        if b in domain and not _is_brand_domain(domain, b):
            reasons.append(f"Looks like {b.title()} but the address is a different website")
            score += 60
            break
    if re.search(r"(support|security|billing|helpdesk|refund)", local) and domain in FREE_MAIL:
        reasons.append("Official-sounding name on a free email account")
        score += 25
    return {"score": min(100, score), "reasons": reasons, "hard": hard,
            "category": "impersonation" if score else "none"}


def _is_brand_domain(domain: str, brand: str) -> bool:
    parts = domain.split(".")
    return len(parts) >= 2 and parts[-2] == brand


def score_phone(number: str, reputation: dict | None) -> dict:
    digits = re.sub(r"\D", "", number)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    reasons, score = [], 0
    if len(digits) == 10 and digits[:3] in ONE_RING:
        reasons.append("Area code is outside the US mainland and often used in callback scams")
        score += 45
    if reputation:
        rs = int(reputation.get("score", 0))
        if rs:
            reasons.append(f"Other Guardian users reported this number ({reputation.get('category','scam')})")
            score = max(score, rs)
    return {"score": min(100, score), "reasons": reasons, "hard": False,
            "category": (reputation or {}).get("category") or ("callback_scam" if score else "none")}


async def _maybe_await(v):
    return await v if inspect.isawaitable(v) else v


async def default_fetcher(method: str, url: str, timeout: float) -> tuple[int, str | None] | None:
    """One request, no body read, no redirect following. Returns (status, Location) or None on error."""
    import httpx
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False,
                                     headers={"user-agent": "Guardian-Security-Center"}) as c:
            if method == "HEAD":
                r = await c.head(url)
            else:
                async with c.stream("GET", url) as r:  # headers only; the body is never read
                    pass
        return r.status_code, r.headers.get("location")
    except (httpx.HTTPError, ValueError):
        return None


async def expand(url: str, fetcher=None, hops: int = EXPAND_HOPS, budget: float = EXPAND_BUDGET) -> str:
    """Follow a short link to where it really goes (≤ hops redirects, ≤ budget seconds in total).

    HEAD first; if the host won't answer HEAD, GET without reading the body. Any host that answers
    30x is followed — not only the known shorteners. Returns the final URL (the input if nothing moved).
    """
    fetcher = fetcher or default_fetcher
    cur = _norm(url)
    deadline = time.monotonic() + budget
    seen = {cur}
    for _ in range(hops):
        remaining = deadline - time.monotonic()
        if remaining <= 0.05 or _private_host(cur):
            break  # never let a phone make this server poke at the LAN or itself
        res = await fetcher("HEAD", cur, remaining)
        if res is None or res[0] in (405, 403, 404, 501) or (res[0] >= 400 and not res[1]):
            remaining = deadline - time.monotonic()
            if remaining <= 0.05:
                break
            res = await fetcher("GET", cur, remaining)
        if not res or not (300 <= res[0] < 400) or not res[1]:
            break
        nxt = urljoin(cur, res[1].strip())
        if not nxt.lower().startswith(("http://", "https://")) or nxt in seen:
            break
        seen.add(nxt)
        cur = nxt
    return cur


def _private_host(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower().strip("[]")
    if not host or host == "localhost" or host.endswith((".local", ".localhost", ".internal", ".lan", ".home")):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return not ip.is_global


def is_shortener(url: str) -> bool:
    host = (urlparse(_norm(url)).hostname or "").lower()
    return host in SHORTENERS or host.removeprefix("www.") in SHORTENERS


class Checker:
    def __init__(self, ai, check_site=None, lookup_caller=None, fetcher=None, link_signals=None):
        self.ai = ai
        self.check_site = check_site
        self.lookup_caller = lookup_caller
        self.fetcher = fetcher  # tests inject one; None = real HEAD/GET requests
        self.link_signals = list(link_signals or [])   # optional extras: async fn(url) -> dict | None
        self.signal_budget = SIGNAL_BUDGET

    async def check(self, content: str, kind: str | None = None, tags: set | None = None) -> dict:
        """`tags` switches on cue packs for the person the phone belongs to (kids.cue_tags -> {"teen"})."""
        content = (content or "").strip()[:8000]
        kind = kind or detect_kind(content)
        if kind == "email":
            v = score_email_address(content)
        elif kind == "phone":
            rep = await _maybe_await(self.lookup_caller(content)) if self.lookup_caller else None
            v = score_phone(content, rep)
        elif kind in ("url", "qr"):  # qr = the phone decoded a code and it held a link
            v = await self._url(content, follow=True)
        else:
            v = await self.check_message(content, tags=tags)
        return await self.finalize(v, content, kind)

    async def check_message(self, text: str, sender: str | None = None, links: list[str] | None = None,
                            tags: set | None = None) -> dict:
        """Rules over a message body plus every link in it (and any extra links the caller found).

        Returns the raw rule verdict; `finalize` adds the AI opinion, level and advice.
        """
        v = score_text(text, sender, tags)
        urls = list(dict.fromkeys(URL_RE.findall(text) + [u for u in (links or []) if u]))[:5]
        for u in urls:
            uv = await self._url(u, follow=is_shortener(u))
            if uv["score"] > 0:
                v["reasons"] += [r for r in uv["reasons"][:3] if r not in v["reasons"]]
                # message tactics and a bad link are independent evidence: they add up
                v["score"] = min(100, v["score"] + uv["score"] if v["score"] else uv["score"])
                v["hard"] = v["hard"] or uv.get("hard", False)
            if uv.get("expanded"):
                v["expanded"] = uv["expanded"]
        return v

    async def finalize(self, v: dict, content: str, kind: str) -> dict:
        """Ask the AI node when the rules are unsure, then set level and advice."""
        v.setdefault("reasons", [])
        uncertain = 10 <= v["score"] < 90 or (kind == "text" and len(content) > 40 and v["score"] == 0)
        if self.ai and kind in ("text", "url", "qr") and uncertain:
            from .ai import merge
            ai = await self.ai.judge("Is this message or link a scam? The user shared it to check.", content)
            v = merge(v, ai)
        v["kind"] = kind
        v["level"] = level(v["score"])
        v.setdefault("advice", ADVICE["looks_ok_flags"] if v["level"] == "looks_ok" and v["reasons"] else ADVICE[v["level"]])
        return v

    async def _url(self, url: str, follow: bool = False) -> dict:
        final = url
        if follow:
            final = await expand(url, self.fetcher)
        v = await self._url_verdict(final)
        if self.link_signals:
            await self._extra_signals(v, final)
        if final != _norm(url) and final != url:
            v["expanded"] = final
            host = urlparse(final).hostname or final
            v["reasons"].insert(0, f"The short link actually goes to {host}")
        return v

    async def _extra_signals(self, v: dict, url: str) -> None:
        """Run every registered link signal together inside one budget and fold what came back into `v`."""
        target = _norm(url)
        if _private_host(target):
            return

        async def one(fn):
            try:
                return await asyncio.wait_for(_maybe_await(fn(target)), self.signal_budget)
            except Exception:  # noqa: BLE001 - an extra signal is never a reason to fail a check
                return None

        for s in await asyncio.gather(*(one(fn) for fn in list(self.link_signals))):
            if not isinstance(s, dict):
                continue
            pts = int(s.get("score") or 0)
            if pts:
                v["score"] = max(0, min(100, int(v.get("score", 0)) + pts))
            v.setdefault("reasons", [])
            v["reasons"] += [r for r in (s.get("reasons") or []) if r not in v["reasons"]]
            v["hard"] = bool(v.get("hard")) or bool(s.get("hard"))
            if pts > 0 and s.get("category") and v.get("category") in (None, "none"):
                v["category"] = s["category"]
            for k, val in (s.get("extra") or {}).items():
                v[k] = val

    async def _url_verdict(self, url: str) -> dict:
        local = score_link_host(url)
        if not self.check_site:
            return local
        r = await _maybe_await(self.check_site(_norm(url)))
        site = {"score": int(r.get("score", 0)), "reasons": list(r.get("reasons", [])),
                "hard": r.get("action") in ("block", "hold") and int(r.get("score", 0)) >= 80,
                "category": r.get("category", "none")}
        if local["score"] > site["score"]:
            local["reasons"] += [x for x in site["reasons"] if x not in local["reasons"]]
            return local
        site["reasons"] += [x for x in local["reasons"] if x not in site["reasons"]]
        return site


def _norm(u: str) -> str:
    return u if u.lower().startswith("http") else "http://" + u
