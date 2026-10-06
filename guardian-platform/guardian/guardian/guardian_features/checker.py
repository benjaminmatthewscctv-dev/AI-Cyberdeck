"""'Is this legit?' — one entry point for anything a person is unsure about.

Accepts a pasted/shared message (SMS, email, DM, or OCR text from a screenshot),
a link, a phone number, or an email address. Kind is auto-detected.

Screenshots: the phone app runs on-device OCR and sends only the text, so images
never leave the phone. (The AI node can read images too; see ai-node/README.)
"""
from __future__ import annotations

import inspect
import re
from urllib.parse import urlparse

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
]
HARD = {"Asks to install remote-control software", "Asks for a verification or security code"}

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


def score_text(text: str) -> dict:
    t = text.lower()
    hits = [(w, lab) for w, lab, rx in TEXT_SIGNALS if re.search(rx, t, re.I | re.M)]
    score = sum(w for w, _ in hits)
    labels = [lab for _, lab in hits]
    if len(hits) >= 3:
        score += 10  # tactics stacked together are the real tell
    return {"score": min(100, score), "reasons": labels, "hard": any(l in HARD for l in labels),
            "category": _category(labels)}


def _category(labels: list[str]) -> str:
    order = [("remote-control", "tech_support"), ("gift card", "gift_card"), ("code", "account_takeover"),
             ("toll", "toll_smishing"), ("Package", "delivery_smishing"), ("government", "impersonation"),
             ("arrest", "impersonation"), ("Family emergency", "family_emergency"), ("job", "job_scam"),
             ("Prize", "prize"), ("payment app", "payment_scam"), ("locked", "account_takeover")]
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


class Checker:
    def __init__(self, ai, check_site=None, lookup_caller=None):
        self.ai = ai
        self.check_site = check_site
        self.lookup_caller = lookup_caller

    async def check(self, content: str, kind: str | None = None) -> dict:
        content = (content or "").strip()[:8000]
        kind = kind or detect_kind(content)
        if kind == "email":
            v = score_email_address(content)
        elif kind == "phone":
            rep = await _maybe_await(self.lookup_caller(content)) if self.lookup_caller else None
            v = score_phone(content, rep)
        elif kind == "url":
            v = await self._url(content)
        else:
            v = score_text(content)
            urls = [u for u in URL_RE.findall(content)][:5]
            for u in urls:
                uv = await self._url(u)
                if uv["score"] > 0:
                    v["reasons"] += [r for r in uv["reasons"][:3] if r not in v["reasons"]]
                    # message tactics and a bad link are independent evidence: they add up
                    v["score"] = min(100, v["score"] + uv["score"] if v["score"] else uv["score"])
                    v["hard"] = v["hard"] or uv.get("hard", False)
        v.setdefault("reasons", [])
        uncertain = 10 <= v["score"] < 90 or (kind == "text" and len(content) > 40 and v["score"] == 0)
        if self.ai and kind in ("text", "url") and uncertain:
            from .ai import merge
            ai = await self.ai.judge("Is this message or link a scam? The user shared it to check.", content)
            v = merge(v, ai)
        v["kind"] = kind
        v["level"] = level(v["score"])
        v.setdefault("advice", ADVICE["looks_ok_flags"] if v["level"] == "looks_ok" and v["reasons"] else ADVICE[v["level"]])
        return v

    async def _url(self, url: str) -> dict:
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
