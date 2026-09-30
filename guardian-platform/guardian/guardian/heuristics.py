"""Fast, offline scoring of a hostname. Runs on every unknown domain in well under a millisecond."""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

from . import domains

# brand token -> registrable domains the brand actually uses
BRANDS: dict[str, set[str]] = {
    "microsoft": {"microsoft.com", "live.com", "office.com", "office365.com", "microsoftonline.com",
                  "windows.com", "windowsupdate.com", "msn.com", "bing.com", "outlook.com", "xbox.com",
                  "skype.com", "azure.com", "sharepoint.com", "onedrive.com", "msftconnecttest.com",
                  "microsoft365.com", "msauth.net", "msftauth.net", "azureedge.net", "aka.ms", "msedge.net"},
    "windows": {"windows.com", "microsoft.com", "windowsupdate.com"},
    "outlook": {"outlook.com", "live.com", "office.com", "microsoft.com"},
    "office": {"office.com", "office365.com", "microsoft.com", "microsoft365.com"},
    "hotmail": {"hotmail.com", "live.com", "outlook.com"},
    "apple": {"apple.com", "icloud.com", "me.com", "mzstatic.com", "apple-cloudkit.com", "cdn-apple.com",
              "apple.news"},
    "icloud": {"icloud.com", "apple.com"},
    "itunes": {"itunes.com", "apple.com"},
    "paypal": {"paypal.com", "paypalobjects.com", "paypal.me", "braintreegateway.com"},
    "amazon": {"amazon.com", "amazonaws.com", "media-amazon.com", "ssl-images-amazon.com",
               "amazon-adsystem.com", "amazontrust.com", "amazonpay.com", "aboutamazon.com", "a2z.com"},
    "netflix": {"netflix.com", "nflxvideo.net", "nflximg.net", "nflxext.com", "nflxso.net"},
    "google": {"google.com", "googleapis.com", "gstatic.com", "googleusercontent.com", "gmail.com",
               "youtube.com", "googlevideo.com", "doubleclick.net", "googlesyndication.com",
               "google-analytics.com", "googletagmanager.com", "withgoogle.com", "g.co", "goo.gl"},
    "gmail": {"gmail.com", "google.com"},
    "facebook": {"facebook.com", "fbcdn.net", "facebook.net", "fb.com", "messenger.com", "meta.com"},
    "instagram": {"instagram.com", "cdninstagram.com", "facebook.com"},
    "chase": {"chase.com", "jpmorganchase.com", "jpmorgan.com"},
    "wellsfargo": {"wellsfargo.com", "wf.com"},
    "bankofamerica": {"bankofamerica.com", "bofa.com"},
    "citibank": {"citi.com", "citibank.com", "citigroup.com"},
    "capitalone": {"capitalone.com"},
    "usbank": {"usbank.com"},
    "regions": {"regions.com"},
    "truist": {"truist.com"},
    "coinbase": {"coinbase.com", "cbhq.net"},
    "binance": {"binance.com", "binance.us", "bnbstatic.com"},
    "venmo": {"venmo.com"},
    "zelle": {"zellepay.com"},
    "cashapp": {"cash.app", "cashapp.com", "squareup.com"},
    "geeksquad": {"geeksquad.com", "bestbuy.com"},
    "bestbuy": {"bestbuy.com"},
    "norton": {"norton.com", "nortonlifelock.com", "gen.com", "symantec.com"},
    "mcafee": {"mcafee.com"},
    "avast": {"avast.com", "avg.com"},
    "walmart": {"walmart.com", "walmartimages.com"},
    "costco": {"costco.com"},
    "usps": {"usps.com"},
    "fedex": {"fedex.com"},
    "irs": {"irs.gov"},
    "att": {"att.com", "att.net"},
    "ssa": {"ssa.gov"},
    "fbi": {"fbi.gov"},
    "socialsecurity": {"ssa.gov"},
    "redstone": {"redstonefcu.org"},
    "medicare": {"medicare.gov", "cms.gov"},
    "verizon": {"verizon.com", "verizonwireless.com", "vzw.com"},
    "xfinity": {"xfinity.com", "comcast.net", "comcast.com"},
    "spectrum": {"spectrum.com", "spectrum.net", "charter.com"},
    "docusign": {"docusign.com", "docusign.net"},
    "dropbox": {"dropbox.com", "dropboxusercontent.com"},
    "adobe": {"adobe.com", "adobelogin.com", "typekit.net", "adobe.io"},
    "linkedin": {"linkedin.com", "licdn.com"},
    "steamcommunity": {"steamcommunity.com", "steampowered.com"},
    "anydesk": {"anydesk.com"},
    "teamviewer": {"teamviewer.com"},
}
ALL_OFFICIAL = set().union(*BRANDS.values())

# Brands whose names get abused for fake tech support specifically
SUPPORT_BRANDS = {"microsoft", "windows", "apple", "icloud", "geeksquad", "norton", "mcafee", "avast",
                  "outlook", "office", "hotmail", "gmail", "google", "amazon", "anydesk", "teamviewer"}

LURE_WORDS = {
    "support", "help", "helpdesk", "helpline", "desk", "service", "services", "secure", "security",
    "verify", "verification", "login", "signin", "logon", "account", "accounts", "update", "alert",
    "alerts", "warning", "recovery", "recover", "refund", "refunds", "billing", "wallet", "unlock",
    "locked", "suspend", "suspended", "confirm", "auth", "id", "customer", "care", "tech",
    "techsupport", "call", "contact", "official", "protect", "protection", "virus", "defender", "fix",
    "error", "cancel", "renew", "renewal", "invoice", "payment", "claim", "reward", "gift", "prize",
    "download", "install", "setup", "remote", "connect", "session",
}
REMOTE_BRANDS = {"anydesk", "teamviewer"}
SUPPORT_LURES = {"support", "help", "helpdesk", "helpline", "desk", "tech", "techsupport", "call",
                 "virus", "defender", "fix", "error", "warning", "alert", "alerts", "protect", "protection"}

SUSPICIOUS_TLDS = {
    "zip", "mov", "top", "xyz", "icu", "cyou", "sbs", "click", "rest", "quest", "support", "help",
    "live", "cfd", "buzz", "monster", "bond", "lol", "online", "site", "website", "fun", "space",
    "tk", "ml", "ga", "cf", "gq", "work", "country", "stream", "download", "review", "loan", "win",
    "bid", "vip", "sbs", "autos", "beauty", "hair", "skin", "mom", "pro",
}
GENERIC_SUFFIXES = {"com", "net", "org"}
# Two-letter TLDs that are free, resold as generics, or routinely abused: brand.<one of these> is
# not "the official country site" and gets scored like any other brand-in-name domain.
FREE_OR_ABUSED_CC = {"tk", "ml", "ga", "cf", "gq", "ws", "cc", "to", "me", "tv", "co", "io", "ai", "so", "sh",
                     "ac", "st", "nu", "pw", "su", "cm", "om", "cx", "gl", "vu", "ly", "is", "im", "la", "pe"}

# common visual swaps used in look-alike names
CONFUSABLES = [("rn", "m"), ("vv", "w"), ("0", "o"), ("1", "l"), ("3", "e"), ("5", "s"), ("4", "a"),
               ("7", "t"), ("8", "b"), ("!", "i")]

TOKEN_SPLIT = re.compile(r"[.\-_]+")

# Cyrillic/Greek letters that look like Latin ones
HOMOGLYPHS = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i", "ј": "j", "ԁ": "d",
    "ѕ": "s", "ɡ": "g", "ո": "n", "ν": "v", "ο": "o", "α": "a", "ı": "i", "ӏ": "l", "ք": "q", "ԝ": "w",
    "һ": "h", "к": "k", "м": "m", "т": "t", "в": "b", "н": "h",
})


@dataclass
class Assessment:
    score: int = 0
    category: str | None = None
    reasons: list[str] = field(default_factory=list)
    source: str = "heuristic"
    deep: bool = False

    def add(self, points: int, reason: str, category: str | None = None) -> None:
        self.score += points
        self.reasons.append(reason)
        if category and (self.category is None or CATEGORY_RANK[category] > CATEGORY_RANK[self.category]):
            self.category = category

    def merge(self, points: int, reasons: list[str], category: str | None) -> None:
        self.score += points
        self.reasons.extend(r for r in reasons if r not in self.reasons)
        if category and (self.category is None or CATEGORY_RANK[category] > CATEGORY_RANK[self.category]):
            self.category = category

    def to_dict(self) -> dict:
        return {"score": self.score, "category": self.category, "reasons": self.reasons,
                "source": self.source, "deep": self.deep}

    def clamp(self) -> "Assessment":
        self.score = max(0, min(100, self.score))
        return self


# higher rank wins when several signals disagree about the category
CATEGORY_RANK = {
    "suspicious": 1, "impersonation": 2, "fake_support": 3, "payment_scam": 4,
    "credential_harvest": 4, "remote_access": 5, "known_threat": 6,
}


def _entropy(s: str) -> float:
    if not s:
        return 0.0
    counts = Counter(s)
    return -sum(c / len(s) * math.log2(c / len(s)) for c in counts.values())


def _deconfuse(token: str) -> str:
    for a, b in CONFUSABLES:
        token = token.replace(a, b)
    return token


def _brand_in_token(token: str) -> tuple[str | None, bool]:
    """Returns (brand, lure_attached). Matches 'paypal', 'paypalsecure', 'securepaypal'."""
    for brand in BRANDS:
        if token == brand:
            return brand, False
        if len(brand) >= 4 and token.startswith(brand) and token[len(brand):] in LURE_WORDS:
            return brand, True
        if len(brand) >= 4 and token.endswith(brand) and token[: -len(brand)] in LURE_WORDS:
            return brand, True
    return None, False


def _mixed_script(label: str) -> bool:
    scripts = set()
    for ch in label:
        if ch.isalpha():
            name = unicodedata.name(ch, "")
            scripts.add(name.split(" ")[0])
    return len(scripts) > 1 or (scripts and "LATIN" not in scripts and any(c.isascii() for c in label))


def analyze_hostname(host: str) -> Assessment:
    a = Assessment()
    sub, dom, suffix = domains.split(host)
    registered = f"{dom}.{suffix}" if suffix else dom
    labels = host.split(".")

    # Look-alike characters (punycode). Brand checks below run on the Latin look-alike version.
    display_labels = []
    for label in labels:
        if label.startswith("xn--"):
            try:
                display_labels.append(label.encode().decode("idna").translate(HOMOGLYPHS))
            except UnicodeError:
                display_labels.append(label)
        else:
            display_labels.append(label)
    display = ".".join(display_labels)
    for label in labels:
        if label.startswith("xn--"):
            try:
                decoded = label.encode().decode("idna")
            except UnicodeError:
                decoded = ""
            if decoded and _mixed_script(decoded):
                a.add(35, "Uses look-alike characters from different alphabets", "impersonation")
            else:
                a.add(10, "Uses international characters in the address")
            break

    # Brand impersonation
    tld = suffix.split(".")[-1] if suffix else ""
    # amazon.co.uk / paypal.de count as official; paypal.support does not
    official = registered in ALL_OFFICIAL or (dom in BRANDS and (suffix in GENERIC_SUFFIXES
                                                             or (len(tld) == 2 and tld not in FREE_OR_ABUSED_CC)))
    name_part = display[: -len(suffix) - 1] if suffix else display
    tokens = [t for t in TOKEN_SPLIT.split(name_part) if t]
    lures = [t for t in tokens if t in LURE_WORDS]

    if not official:
        hit, attached = None, False
        for t in tokens:
            hit, attached = _brand_in_token(t)
            if hit:
                break
        lookalike = bool(hit) and display != host  # brand spelled with foreign look-alike letters
        if not hit:
            for t in tokens:
                d = _deconfuse(t)
                if d != t:
                    hit, attached = _brand_in_token(d)
                    if hit:
                        lookalike = True
                        break
        if hit:
            support_flavor = hit in SUPPORT_BRANDS and (
                any(t in SUPPORT_LURES for t in tokens) or attached)
            category = "fake_support" if support_flavor else "impersonation"
            if hit in REMOTE_BRANDS:
                category = "remote_access"
            if lookalike:
                a.add(50, f"Spells '{hit}' with look-alike characters on an address {hit} doesn't own", category)
            elif lures or attached:
                a.add(50, f"Pairs the name '{hit}' with words like 'support' or 'login' on an address "
                          f"{hit} doesn't own", category)
            else:
                a.add(30, f"Uses the name '{hit}' on an address {hit} doesn't own",
                      "remote_access" if hit in REMOTE_BRANDS else "impersonation")
        # "paypal.com.account-check.xyz" style
        if any(t in GENERIC_SUFFIXES for t in TOKEN_SPLIT.split(sub or "")):
            a.add(15, "Has another web address hidden inside it", "impersonation")

    if lures and not official:
        a.add(min(8 * len(lures), 24), "Contains pressure words like " + ", ".join(sorted(set(lures))[:3]))

    if tld in SUSPICIOUS_TLDS:
        a.add(10, f"Uses a web ending (.{tld}) that scammers use often")

    if display.count("-") >= 3:
        a.add(10, "Has an unusual number of hyphens")
    if len(labels) >= 5:
        a.add(8, "Has an unusually long chain of sub-addresses")
    if "-" not in dom and len(dom) >= 10 and not official:
        vowels = sum(c in "aeiou" for c in dom) / len(dom)
        if vowels < 0.2 and _entropy(dom) > 3.0:
            a.add(10, "Name looks randomly generated")
    return a.clamp()
