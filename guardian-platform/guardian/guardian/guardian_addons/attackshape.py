"""Attack-shape tagging.

Turns a capture session — redacted transcript lines plus desktop/browser events — into the thing
that is actually worth keeping: a set of tags describing *what the scammer did*, an ordered
sequence signature, and a score. No content survives into the output, only the shape.

Event dicts (all optional keys beyond "t" and "kind"):
    {"t": 1712.3, "kind": "transcript", "text": "..."}                 already redacted
    {"t": ..., "kind": "search", "query": "..."}
    {"t": ..., "kind": "nav", "domain": "example.com", "category": "bank"|"crypto"|"gift"|"payment"|"remote"|None}
    {"t": ..., "kind": "call", "direction": "in"|"out"}
    {"t": ..., "kind": "download", "name": "AnyDesk.exe"}
    {"t": ..., "kind": "process", "name": "anydesk.exe", "parent": "chrome.exe", "signed": False, "signer": None}
    {"t": ..., "kind": "remote_session", "tool": "anydesk", "state": "start"|"end"}
    {"t": ..., "kind": "field_focus", "field": "password"|"account"|"card"|"ssn"|"otp"}
    {"t": ..., "kind": "window", "title": "...", "process": "..."}
    {"t": ..., "kind": "clipboard", "kind2": "crypto"|"number"}

The tag vocabulary is closed (TAGS). The ingest endpoint refuses tags outside it, so a compromised
client cannot smuggle free text into the corpus through the tag field.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .cues import CallState

# tag -> (weight, plain-language label)
TAGS: dict[str, tuple[int, str]] = {
    # transcript-derived
    "impersonated_government":    (25, "Claimed to be a government agency"),
    "impersonated_bank":          (25, "Claimed to be a bank or card company"),
    "impersonated_tech_support":  (20, "Claimed to be tech support"),
    "family_emergency":           (25, "Claimed a family member was in trouble"),
    "prize_lure":                 (15, "Offered a prize or refund"),
    "urgency":                    (15, "Pushed for immediate action"),
    "threats":                    (20, "Threatened arrest, fines or shutoff"),
    "secrecy":                    (25, "Told the victim to keep it secret"),
    "asked_routing_number":       (35, "Asked for a routing number"),
    "asked_account_number":       (30, "Asked for an account number"),
    "asked_card_number":          (30, "Asked for a card number"),
    "asked_ssn":                  (30, "Asked for a Social Security number"),
    "asked_otp":                  (35, "Asked for a one-time code"),
    "asked_password":             (30, "Asked for a password or PIN"),
    "asked_gift_cards":           (40, "Demanded payment in gift cards"),
    "asked_wire_transfer":        (35, "Demanded a wire transfer"),
    "mentioned_bitcoin_atm":      (40, "Directed to a Bitcoin / crypto ATM"),
    "asked_crypto":               (30, "Demanded payment in cryptocurrency"),
    "instructed_cash_withdrawal": (35, "Told to withdraw cash"),
    "courier_pickup":             (40, "Arranged a courier to collect cash or cards"),
    "instructed_stay_on_line":    (30, "Told to stay on the line"),
    "refund_overpayment":         (35, "Fake refund / overpayment routine"),
    "remote_tool_requested":      (35, "Asked the victim to install remote-control software"),
    "callback_number":            (10, "Gave a number to call back"),
    "automated_caller":           (15, "Caller was a recording or an AI voice agent"),
    "asked_move_money":           (30, "Told to move money to a 'safe' account"),
    # event-derived
    "support_number_search":      (15, "Victim searched for a support phone number"),
    "remote_tool_downloaded":     (30, "Remote-control installer downloaded"),
    "remote_tool_installed":      (30, "Remote-control tool started"),
    "remote_tool_unsigned":       (25, "Remote-control tool is unsigned or renamed"),
    "remote_spawned_by_browser":  (20, "Remote tool launched straight from the browser"),
    "remote_session_active":      (15, "A remote-control session was open"),
    "bank_site_during_remote":    (45, "Bank site opened while remote control was active"),
    "payment_site_during_call":   (30, "Payment / crypto / gift card site opened during the call"),
    "credential_field_during_remote": (35, "Password or account field used during remote control"),
    "search_call_download_chain": (35, "Search → call → download within an hour"),
    "crypto_address_clipboard":   (25, "Crypto address copied to clipboard"),
    "fake_alert_page":            (25, "Fake virus / lock-screen page shown"),
}
_CODES = {  # sequence-signature letters
    "search": "S", "call": "C", "download": "D", "process": "P", "remote_session": "R",
    "nav": "N", "field_focus": "F", "clipboard": "K", "window": "W",
}
LEVELS = ((75, "danger"), (50, "warning"), (25, "caution"), (0, "clear"))

REMOTE_TOOLS = re.compile(r"(?i)(?<![a-z])(anydesk|teamviewer|rustdesk|screenconnect|connectwise|ultraviewer|supremo|"
                          r"logmein|gotoassist|go\s?to\s?assist|splashtop|ammyy|zoho\s?assist|dwagent|remote\s?pc|"
                          r"quick\s?support|quicksupport|bomgar|beyondtrust|aweray|getscreen|hoptodesk|tightvnc|"
                          r"ultravnc|realvnc|chrome\s?remote|remote\s?desktop)(?![a-z])")
SUPPORT_SEARCH = re.compile(r"(?i)\b(support|customer\s?service|help\s?line|helpline|phone|number|contact|"
                            r"refund|cancel|subscription)\b")
BROWSERS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "chrome", "msedge", "firefox",
            "brave", "opera", "safari", "iexplore.exe"}

_TXT: list[tuple[str, re.Pattern]] = [
    ("asked_routing_number", re.compile(r"(?i)\b(routing|aba|transit)\s?(number|no)?\b|\[ROUTING\]")),
    ("asked_account_number", re.compile(r"(?i)\baccount\s?(number|no|#|details)\b|\[ACCOUNT\]")),
    ("asked_card_number", re.compile(r"(?i)\b(card|debit|credit)\s?(number|no|#|details)\b|\[CARD\]|\bcvv\b|three digits on the back")),
    ("asked_ssn", re.compile(r"(?i)\bsocial\s?(security)?\s?(number|no|#)?\b|\bssn\b|\[SSN\]")),
    ("asked_otp", re.compile(r"(?i)\b(read|tell|give)\s?(me)?\s?(the|that|your)?\s?(code|pin|passcode)\b|\bone[\s\-]?time\s?(code|password)\b|\[CODE\]|\botp\b|code (we|i) (sent|texted)")),
    ("asked_password", re.compile(r"(?i)\b(your|the)\s?(password|pin|passcode)\b")),
    ("asked_gift_cards", re.compile(r"(?i)\b(gift|prepaid|itunes|google\s?play|steam|target|walmart|apple)\s?cards?\b|\[GIFTCARD\]|scratch (off|the back)")),
    ("asked_wire_transfer", re.compile(r"(?i)\bwire\s?(transfer|it|the money)?\b|\bwestern\s?union\b|\bmoneygram\b|\bswift\s?code\b")),
    ("mentioned_bitcoin_atm", re.compile(r"(?i)\b(bitcoin|crypto|coin)\s?(atm|machine|kiosk)\b|\bcoinstar\b")),
    ("asked_crypto", re.compile(r"(?i)\b(bitcoin|btc|ethereum|eth|usdt|tether|crypto|wallet\s?address|\[CRYPTO\])\b")),
    ("instructed_cash_withdrawal", re.compile(r"(?i)\b(withdraw|take out|pull out)\b.{0,40}\b(cash|money|dollars|\[AMOUNT\])|\bgo to (the|your) bank\b|\bcash out\b")),
    ("courier_pickup", re.compile(r"(?i)\b(courier|agent|someone|driver|uber)\b.{0,40}\b(pick\s?up|collect|come by|come to)\b|\bfedex\b.{0,20}\bcash\b")),
    ("instructed_stay_on_line", re.compile(r"(?i)\b(stay|remain|keep)\s?(on\s?the\s?(line|phone|call))\b|\bdon'?t\s?(hang\s?up|disconnect)\b|\bdo not hang up\b")),
    ("refund_overpayment", re.compile(r"(?i)\b(refund|reimburse|credit)\b.{0,80}\b(too much|extra|overpaid|mistake|by accident|wrong amount)\b|\b(too much|extra|overpaid)\b.{0,60}\b(send|return|give)\s?(it|the difference|back)\b")),
    ("remote_tool_requested", re.compile(r"(?i)\b(download|install|open|go to|type in)\b.{0,50}(anydesk|teamviewer|rustdesk|ultraviewer|supremo|quick\s?support|remote|screen\s?share|share your screen)|\blet me (see|access|control) your (screen|computer)\b|\bremote (access|control|into)\b")),
    ("asked_move_money", re.compile(r"(?i)\b(safe|secure|protected|government|temporary|new)\s?account\b|\bmove (the|your) (money|funds|savings)\b|\btransfer (the|your) (money|funds|savings)\b")),
    ("callback_number", re.compile(r"(?i)\b(call|reach)\s?(me|us)?\s?(back)?\s?(at|on)\b.{0,20}\[PHONE\]|\[PHONE\].{0,20}\b(extension|ext)\b")),
    ("secrecy", re.compile(r"(?i)\b(don'?t|do not|never)\s?(tell|mention|discuss|inform|say anything)\b|\bkeep (this|it) (between|confidential|secret|private|quiet)\b|\bnobody (needs to|should|can) know\b")),
]
_CUE_TO_TAG = {
    "gov_impersonation": "impersonated_government", "bank_impersonation": "impersonated_bank",
    "tech_support": "impersonated_tech_support", "remote_access": "remote_tool_requested",
    "urgency": "urgency", "threats": "threats", "secrecy": "secrecy", "family_emergency": "family_emergency",
    "prize_lure": "prize_lure", "callback_number": "callback_number", "automated_caller": "automated_caller", "message_lure": None, "payment_odd": None,
    "credential_request": None,
}


@dataclass
class Shape:
    tags: dict[str, list[str]] = field(default_factory=dict)   # tag -> evidence lines (redacted, short)
    sequence: str = ""
    score: int = 0
    level: str = "clear"
    duration_s: float = 0.0
    counts: dict[str, int] = field(default_factory=dict)

    def add(self, tag: str, evidence: str = "") -> None:
        if tag not in TAGS:
            return
        ev = self.tags.setdefault(tag, [])
        if evidence and evidence not in ev and len(ev) < 3:
            ev.append(evidence[:140])

    def to_dict(self) -> dict:
        return {"tags": sorted(self.tags), "evidence": self.tags, "sequence": self.sequence, "score": self.score,
                "level": self.level, "duration_s": round(self.duration_s, 1), "counts": self.counts,
                "labels": {t: TAGS[t][1] for t in self.tags}}


def _level(score: int) -> str:
    for th, name in LEVELS:
        if score >= th:
            return name
    return "clear"


def analyze_session(events: list[dict]) -> Shape:
    shape = Shape()
    if not events:
        return shape
    events = sorted(events, key=lambda e: float(e.get("t", 0)))
    t0, t1 = float(events[0].get("t", 0)), float(events[-1].get("t", 0))
    shape.duration_s = max(0.0, t1 - t0)
    cs = CallState()
    seq: list[str] = []
    remote_since: float | None = None
    call_since: float | None = None
    last_search: float | None = None
    last_call: float | None = None
    counts: dict[str, int] = {}

    for e in events:
        k = e.get("kind", "")
        t = float(e.get("t", 0))
        counts[k] = counts.get(k, 0) + 1
        if k in _CODES and (not seq or seq[-1] != _CODES[k]):
            seq.append(_CODES[k])

        if k == "transcript":
            text = e.get("text", "") or ""
            for cue in cs.feed(text):
                tag = _CUE_TO_TAG.get(cue.key)
                if tag:
                    shape.add(tag, cue.evidence)
            for tag, pat in _TXT:
                m = pat.search(text)
                if m:
                    shape.add(tag, m.group(0))
        elif k == "search":
            q = e.get("query", "") or ""
            last_search = t
            if SUPPORT_SEARCH.search(q):
                shape.add("support_number_search", q)
        elif k == "call":
            call_since = t
            last_call = t
        elif k == "download":
            n = e.get("name", "") or ""
            if REMOTE_TOOLS.search(n):
                shape.add("remote_tool_downloaded", n)
            if last_search is not None and last_call is not None and last_search <= last_call <= t and t - last_search <= 3600:
                shape.add("search_call_download_chain", n)
        elif k == "process":
            n = (e.get("name") or "") + " " + (e.get("path") or "")
            if REMOTE_TOOLS.search(n):
                shape.add("remote_tool_installed", e.get("name", ""))
                remote_since = remote_since or t
                if e.get("signed") is False:
                    shape.add("remote_tool_unsigned", e.get("name", ""))
                if (e.get("parent") or "").lower() in BROWSERS:
                    shape.add("remote_spawned_by_browser", e.get("parent", ""))
        elif k == "remote_session":
            if e.get("state", "start") == "start":
                remote_since = t
                shape.add("remote_session_active", e.get("tool", ""))
            else:
                remote_since = None
        elif k == "nav":
            cat = e.get("category")
            dom = e.get("domain", "")
            if cat == "bank" and remote_since is not None:
                shape.add("bank_site_during_remote", dom)
            if cat in ("crypto", "gift", "payment") and (call_since is not None or remote_since is not None):
                shape.add("payment_site_during_call", dom)
            if cat == "remote":
                shape.add("remote_tool_requested", dom)
        elif k == "field_focus":
            if remote_since is not None and e.get("field") in ("password", "account", "card", "ssn", "otp", "routing"):
                shape.add("credential_field_during_remote", e.get("field", ""))
        elif k == "window":
            title = (e.get("title") or "").lower()
            if re.search(r"(virus|infected|locked|warning|alert|call (now|immediately)|microsoft support|error code)", title):
                shape.add("fake_alert_page", e.get("title", ""))
            if REMOTE_TOOLS.search(e.get("process", "") or title):
                shape.add("remote_tool_installed", e.get("process") or e.get("title", ""))
                remote_since = remote_since or t
        elif k == "clipboard":
            if e.get("kind2") == "crypto":
                shape.add("crypto_address_clipboard")

    shape.sequence = ">".join(seq)
    shape.counts = counts
    shape.score = min(100, sum(TAGS[t][0] for t in shape.tags))
    shape.level = _level(shape.score)
    return shape


def known_tags() -> list[str]:
    return sorted(TAGS)
