"""Redaction at capture.

Runs on the transcript / event stream *before* anything is written to disk or sent anywhere.
Victim identifiers become placeholder tags; the shape of the attack survives.

    r = redact("my routing number is 062000019 and account 448812345")
    r.text       -> "my routing number is [ROUTING] and account [ACCOUNT]"
    r.counts     -> {"ROUTING": 1, "ACCOUNT": 1}
    r.indicators -> attacker-side artefacts worth keeping (crypto addresses, callback numbers, emails)

Indicators are the scammer's infrastructure, not the victim's identity. They are still removed from
the text and returned separately; the cluster store only treats phones/emails as attacker-side once
the same value has been reported from more than one household, which is what naturally filters out
a victim's own number.

Order matters: specific patterns (SSN, card, routing) run before the generic long-number catch-all.
Currency amounts are protected because "asked for $4,000" is a training signal, not an identifier.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

TAGS = ("SSN", "CARD", "ROUTING", "ACCOUNT", "CODE", "GIFTCARD", "CRYPTO", "PHONE", "EMAIL", "DOB",
        "ADDRESS", "NAME", "NUMBER", "AMOUNT")

_WORD_DIGITS = {"zero": "0", "oh": "0", "o": "0", "one": "1", "two": "2", "three": "3", "four": "4",
                "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9"}
_SPOKEN = re.compile(r"\b(?:(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)[\s\-]+){5,}"
                     r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)\b", re.I)

_AMOUNT = re.compile(r"(?:\$|usd\s?)\s?\d{1,3}(?:,\d{3})*(?:\.\d{2})?|\b\d{1,3}(?:,\d{3})+(?:\.\d{2})?\s?(?:dollars|bucks)\b"
                     r"|\b\d{2,6}\s?(?:dollars|bucks)\b", re.I)
_SSN = re.compile(r"\b(?!000|666|9\d{2})\d{3}[\s\-]?(?!00)\d{2}[\s\-]?(?!0000)\d{4}\b")
_CARDISH = re.compile(r"\b\d(?:[ \-]?\d){12,18}\b")
_ROUTINGISH = re.compile(r"\b\d{9}\b")
_ACCOUNT = re.compile(r"(?i)(?:account|acct|member|loan|policy|customer)\s?(?:number|no\.?|#|id)?\s?(?:is|:)?\s?(\d(?:[ \-]?\d){4,16})\b")
_CODE = re.compile(r"(?i)(?:code|pin|passcode|one[\s\-]?time|otp|verification)\D{0,25}?\b(\d{4,8})\b")
_GIFT = re.compile(r"(?i)(?:gift\s?card|card\s?number|claim\s?code|redeem)\D{0,25}?\b([a-z0-9]{4}(?:[\s\-]?[a-z0-9]{4}){2,4})\b")
_BTC = re.compile(r"\b(?:bc1[a-z0-9]{25,62}|[13][a-km-zA-HJ-NP-Z1-9]{25,34})\b")
_ETH = re.compile(r"\b0x[a-fA-F0-9]{40}\b")
_PHONE = re.compile(r"(?<!\d)(?:\+?1[\s\-.]?)?\(?\d{3}\)?[\s\-.]?\d{3}[\s\-.]?\d{4}(?!\d)")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_DOB = re.compile(r"(?i)(?:born|birth(?:day|date)?|dob)\D{0,20}?\b(\d{1,2}[/\-. ]\d{1,2}[/\-. ]\d{2,4}|"
                  r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s\d{1,2},?\s\d{4})")
_ADDRESS = re.compile(r"\b\d{1,6}\s+(?:[A-Za-z]+\s){1,3}(?:street|st|avenue|ave|road|rd|drive|dr|lane|ln|blvd|"
                      r"boulevard|court|ct|way|circle|cir|place|pl|trail|trl|parkway|pkwy|highway|hwy)\b\.?", re.I)
_NAME = re.compile(r"(?i)\b(?:my name is|this is|i am|i'm|you're speaking with|speaking with|name's|calling for)\s+"
                   r"((?:[A-Za-z][a-z']+)(?:\s+[A-Za-z][a-z']+)?)\b")
_NAME_STOP = {"calling", "from", "with", "the", "a", "an", "your", "not", "going", "sorry", "here", "about",
              "officer", "agent", "so", "just", "very", "really", "afraid", "sure", "gonna", "going", "unable"}
_LONGNUM = re.compile(r"\b\d{6,}\b")
_PROTECT = "\x00A%d\x00"


@dataclass
class Redacted:
    text: str
    counts: dict[str, int] = field(default_factory=dict)
    indicators: list[dict] = field(default_factory=list)   # {"kind": "crypto"|"phone"|"email", "value": str}

    def add(self, tag: str) -> str:
        self.counts[tag] = self.counts.get(tag, 0) + 1
        return f"[{tag}]"


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        alt = not alt
    return total % 10 == 0


def _aba(digits: str) -> bool:
    if len(digits) != 9:
        return False
    w = (3, 7, 1) * 3
    return sum(int(d) * m for d, m in zip(digits, w)) % 10 == 0 and digits[:2] not in ("00",)


def spoken_digits_to_numeric(text: str) -> str:
    """'four one five five five one two one two' -> '415555 1212'-style digit runs, so the numeric
    patterns below can see numbers a speech recogniser spelled out."""
    def repl(m: re.Match) -> str:
        words = re.split(r"[\s\-]+", m.group(0).strip())
        return "".join(_WORD_DIGITS.get(w.lower(), "") for w in words)
    return _SPOKEN.sub(repl, text)


def redact(text: str) -> Redacted:
    r = Redacted(text="")
    t = spoken_digits_to_numeric(text or "")
    protected: list[str] = []

    def protect(m: re.Match) -> str:
        protected.append(m.group(0))
        r.counts["AMOUNT"] = r.counts.get("AMOUNT", 0) + 1
        return _PROTECT % (len(protected) - 1)
    t = _AMOUNT.sub(protect, t)

    def keep_indicator(kind: str, tag: str):
        def _f(m: re.Match) -> str:
            r.indicators.append({"kind": kind, "value": m.group(0).strip()})
            return r.add(tag)
        return _f
    t = _EMAIL.sub(keep_indicator("email", "EMAIL"), t)
    t = _BTC.sub(keep_indicator("crypto", "CRYPTO"), t)
    t = _ETH.sub(keep_indicator("crypto", "CRYPTO"), t)

    t = _SSN.sub(lambda m: r.add("SSN"), t)

    def card(m: re.Match) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        return r.add("CARD") if _luhn(digits) else m.group(0)
    t = _CARDISH.sub(card, t)

    t = _DOB.sub(lambda m: m.group(0)[: m.start(1) - m.start(0)] + r.add("DOB"), t)
    t = _CODE.sub(lambda m: m.group(0)[: m.start(1) - m.start(0)] + r.add("CODE"), t)
    t = _GIFT.sub(lambda m: m.group(0)[: m.start(1) - m.start(0)] + r.add("GIFTCARD"), t)
    t = _ACCOUNT.sub(lambda m: m.group(0)[: m.start(1) - m.start(0)] + r.add("ACCOUNT"), t)
    t = _ROUTINGISH.sub(lambda m: r.add("ROUTING") if _aba(m.group(0)) else m.group(0), t)
    t = _PHONE.sub(keep_indicator("phone", "PHONE"), t)
    t = _ADDRESS.sub(lambda m: r.add("ADDRESS"), t)

    def name(m: re.Match) -> str:
        first = m.group(1).split()[0].lower()
        if first in _NAME_STOP:
            return m.group(0)
        return m.group(0)[: m.start(1) - m.start(0)] + r.add("NAME")
    t = _NAME.sub(name, t)
    t = _LONGNUM.sub(lambda m: r.add("NUMBER"), t)

    for i, val in enumerate(protected):
        t = t.replace(_PROTECT % i, val)
    r.text = re.sub(r"[ \t]{2,}", " ", t).strip()
    return r


def redact_event(event: dict, text_keys: tuple[str, ...] = ("text", "title", "cmdline", "query", "url", "name")) -> dict:
    """Redact the free-text fields of a capture event in place and return it."""
    for k in text_keys:
        v = event.get(k)
        if isinstance(v, str) and v:
            event[k] = redact(v).text
    return event


if __name__ == "__main__":   # quick manual check
    import sys
    print(redact(" ".join(sys.argv[1:]) or "my name is Ben, routing 062000019, card 4111 1111 1111 1111, call 256-555-0199, send to bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq, $4,000").__dict__)
