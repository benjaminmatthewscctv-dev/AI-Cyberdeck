"""Marketplace & rental checks — Facebook Marketplace, Craigslist, OfferUp, rental ads.

Input is the listing text and/or the seller's messages (pasted or shared), plus
optional numbers the app can pull from the share card: asking price and a typical
price the person expects (from their own search or our hint).
"""
from __future__ import annotations

import re

from .ai import merge
from .checker import ADVICE, level

SIGNALS = [
    (30, "Wants a deposit or payment before you see it", r"\b(deposit|hold (it|the (place|unit|item))|reserve)\b.{0,60}\b(before|first|to (see|view|hold))\b|\bpay (first|upfront|before)"),
    (28, "Owner or seller is 'away' and can't meet", r"\b(out of (town|the country|state)|deployed|missionary|overseas|on assignment|moved for work)\b"),
    (25, "Wants to move the chat off the app", r"\b(text|whatsapp|telegram|signal|email) me\b|\bmy (number|email) is\b|\bcontact me (on|at|via)\b"),
    (30, "Asks for a code sent to your phone", r"\b(code|verification)\b.{0,40}\b(google|sent to you|to verify you'?re real)\b|\bsend (me )?the (6|six)[- ]digit\b"),
    (28, "Payment method with no buyer protection", r"\b(zelle|cash ?app|venmo friends|gift ?card|wire|western union|crypto|bitcoin)\b"),
    (30, "Overpayment or cashier's check", r"\b(cashier'?s check|money order)\b|\b(overpa(y|id)|send (back|the difference|the rest))\b"),
    (20, "Shipping only / my courier will pick up", r"\b(ship(ping)? only|courier|my mover|fedex will pick|shipping agent)\b"),
    (18, "Pressure to decide fast", r"\b(many (people|buyers) interested|first come|today only|asap|other offers)\b"),
    (16, "Keys or item mailed after payment", r"\b(mail|send) (you )?the keys\b|\bkeys (will be )?(mailed|sent)\b"),
    (15, "Account or profile looks brand new", r"\b(new (account|profile)|joined (this|last) (week|month))\b"),
]
HARD = {"Asks for a code sent to your phone", "Overpayment or cashier's check"}


def score_listing(text: str, price: float | None = None, typical: float | None = None) -> dict:
    t = (text or "").lower()
    hits = [(w, lab) for w, lab, rx in SIGNALS if re.search(rx, t, re.I)]
    score = sum(w for w, _ in hits)
    reasons = [lab for _, lab in hits]
    if price and typical and typical > 0 and price < 0.6 * typical:
        pct = round(100 * (1 - price / typical))
        reasons.insert(0, f"Price is about {pct}% below what this usually costs")
        score += 25 if pct < 60 else 35
    if len(hits) >= 3:
        score += 10
    return {"score": min(100, score), "reasons": reasons, "hard": any(r in HARD for r in reasons),
            "category": "rental_scam" if re.search(r"\b(rent|lease|apartment|house|bedroom|landlord)\b", t) else "marketplace_scam"}


async def check_listing(ai, text: str, price=None, typical=None) -> dict:
    v = score_listing(text, price, typical)
    if ai and len(text) > 30 and v["score"] < 90:
        extra = f"\n(asking price {price}, typical {typical})" if price else ""
        v = merge(v, await ai.judge("Is this marketplace listing or rental ad, or the seller's messages, a scam?", text + extra))
    if v["score"] < 10:
        v["category"] = "none"
    v["level"] = level(v["score"])
    v.setdefault("advice", {
        "scam_likely": "Don't send money or codes. Only buy where you can see it in person, and pay in person.",
        "caution": "Meet in a public place (many police stations have safe-exchange spots), see it first, and pay on the spot.",
        "looks_ok": ADVICE["looks_ok"],
    }[v["level"]])
    return v
