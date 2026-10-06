"""Payment pause — three quick questions before money leaves.

The phone app shows this when the person opens a payment flow (or taps
"Before I pay"). Nothing about the payee is sent: only the answers, the method
and an amount bucket. Banks/credit unions can embed the same endpoint in their
own app (B2B2C).
"""
from __future__ import annotations

QUESTIONS = [
    {"id": "they_contacted", "text": "Did they reach out to you first (call, text, email, pop-up)?", "weight": 25},
    {"id": "rushed", "text": "Are they rushing you or saying something bad will happen if you wait?", "weight": 25},
    {"id": "secret", "text": "Did they ask you to keep it secret or not tell your bank or family?", "weight": 35},
    {"id": "on_phone_now", "text": "Are they on the phone with you right now?", "weight": 20},
    {"id": "never_met", "text": "Have you never met this person face to face?", "weight": 15},
    {"id": "protect_money", "text": "Did they say you need to move money to 'protect' it?", "weight": 45},
]
# Methods where money is close to unrecoverable once sent
METHOD_RISK = {"gift_card": 35, "crypto": 35, "crypto_atm": 40, "wire": 30, "cash_mail": 40,
               "zelle": 20, "cash_app": 20, "venmo": 15, "check": 10, "card": 0, "other": 10}
AMOUNT_RISK = {"under_100": 0, "100_999": 5, "1000_4999": 12, "5000_plus": 20}

COOL_OFF_MIN = {"stop": 24 * 60, "slow_down": 30, "go": 0}

# Fixed rules: these combinations are scams essentially every time.
NEVER_LEGIT = [
    ({"protect_money"}, "No real bank or agency ever asks you to move money to keep it safe."),
    ({"secret"}, "Real companies never ask you to hide a payment from your bank or family."),
]


def assess(answers: dict[str, bool], method: str, amount_bucket: str) -> dict:
    yes = {k for k, v in answers.items() if v}
    score = sum(q["weight"] for q in QUESTIONS if q["id"] in yes)
    score += METHOD_RISK.get(method, 10) + AMOUNT_RISK.get(amount_bucket, 5)
    reasons = [q["text"].rstrip("?") for q in QUESTIONS if q["id"] in yes]
    hard = False
    for needed, why in NEVER_LEGIT:
        if needed <= yes:
            reasons.insert(0, why)
            hard = True
    if method in ("gift_card", "crypto_atm") and yes & {"they_contacted", "rushed", "on_phone_now"}:
        reasons.insert(0, "Nobody legitimate asks to be paid with gift cards or a crypto ATM.")
        hard = True
    score = 100 if hard else min(100, score)
    decision = "stop" if score >= 70 else "slow_down" if score >= 40 else "go"
    message = {
        "stop": "Stop. This has the signs of a scam. Hang up, and call your bank or a family member before sending anything.",
        "slow_down": "Take 30 minutes. Call the person or company back using a number you already have, not one they gave you.",
        "go": "This looks ordinary. You're good to go.",
    }[decision]
    return {"score": score, "decision": decision, "hard": hard, "reasons": reasons, "message": message,
            "cool_off_minutes": COOL_OFF_MIN[decision], "notify_contact": decision == "stop",
            "category": f"payment_{method}"}
