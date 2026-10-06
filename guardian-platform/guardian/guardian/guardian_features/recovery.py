"""'I got scammed' recovery mode.

Person picks what happened (can pick several); we merge the playbooks into one
ordered checklist, most time-sensitive first, and track which steps are done.
Steps are written for a stressed, non-technical reader. Review links yearly.
"""
from __future__ import annotations

import json
import time

# priority: lower runs first. Money steps are first because banks can sometimes recall payments
# only within hours.
STEPS = {
    "call_bank": (1, "Call your bank or card company now", "Use the number on the back of your card. Say 'I was scammed' and ask them to stop or recall the payment and watch the account."),
    "gift_card_issuer": (2, "Call the gift card company", "Use the number on the back of the card or the company's official website. Have the card numbers and receipt ready. Sometimes unused balances can be frozen."),
    "crypto_report": (2, "Contact the crypto ATM or exchange", "Call the number printed on the ATM or receipt. Ask them to flag the wallet address. Recovery is rare, but the report helps."),
    "wire_recall": (1, "Ask for a wire recall", "Call the bank or service you sent it from (Western Union, MoneyGram, your bank) and ask for a recall right away."),
    "disconnect_device": (1, "Disconnect the computer from the internet", "Unplug the network cable or turn off Wi-Fi. Don't let anyone back in. Then uninstall the remote-control app they had you install."),
    "device_cleanup": (4, "Get the computer checked", "Have a trusted local shop or family member scan it. Don't call any number from a pop-up."),
    "change_passwords": (3, "Change your passwords", "Start with email, then banking. Use a different password for each. Turn on 2-step sign-in."),
    "email_recovery": (3, "Lock down your email", "Change the password and check that the recovery phone and email are yours. Sign out of all other devices."),
    "credit_freeze": (3, "Freeze your credit (free)", "Freeze at all three: equifax.com, experian.com and transunion.com. It stops new accounts in your name. You can lift it any time."),
    "identity_theft": (4, "File an identity theft report", "Go to IdentityTheft.gov. It builds your recovery plan and the official report you'll need."),
    "phone_carrier": (2, "Call your phone carrier", "Ask them to add a port-out PIN and check nobody moved your number to a new SIM."),
    "report_ftc": (5, "Report it to the FTC", "ReportFraud.ftc.gov. It takes about 10 minutes and helps stop the people who did this."),
    "report_ic3": (5, "Report it to the FBI", "ic3.gov, for online scams. Include dates, amounts and any usernames or numbers they used."),
    "police_report": (6, "Make a police report", "Your local non-emergency line. Banks and insurers often ask for the report number."),
    "tell_someone": (6, "Tell someone you trust", "This happens to smart, careful people every day. Scammers count on embarrassment to keep people quiet. AARP's free Fraud Watch helpline (877-908-3360) has trained volunteers to talk it through."),
    "watch_recovery_scams": (7, "Watch for 'recovery' scams", "Anyone who contacts you offering to get your money back for a fee is the same kind of scam. Real agencies never charge."),
}

PLAYBOOKS = {
    "paid_card": ("I paid with a debit or credit card", ["call_bank", "report_ftc", "tell_someone", "watch_recovery_scams"]),
    "paid_bank_app": ("I sent money with Zelle, Cash App, Venmo or my bank app", ["call_bank", "report_ftc", "report_ic3", "tell_someone", "watch_recovery_scams"]),
    "paid_gift_card": ("I paid with gift cards", ["gift_card_issuer", "report_ftc", "tell_someone", "watch_recovery_scams"]),
    "paid_wire": ("I sent a wire or used Western Union / MoneyGram", ["wire_recall", "call_bank", "report_ftc", "report_ic3", "police_report", "watch_recovery_scams"]),
    "paid_crypto": ("I paid with crypto or a Bitcoin ATM", ["crypto_report", "report_ic3", "report_ftc", "police_report", "watch_recovery_scams"]),
    "remote_access": ("I let someone control my computer", ["disconnect_device", "call_bank", "change_passwords", "email_recovery", "device_cleanup", "report_ftc"]),
    "gave_password": ("I gave out a password or a code", ["email_recovery", "change_passwords", "call_bank", "phone_carrier"]),
    "gave_ssn": ("I gave out my Social Security number", ["credit_freeze", "identity_theft", "call_bank", "phone_carrier", "report_ftc"]),
}


def build(store, device: str, picks: list[str]) -> dict:
    picks = [p for p in picks if p in PLAYBOOKS]
    ids = []
    for p in picks:
        for s in PLAYBOOKS[p][1]:
            if s not in ids:
                ids.append(s)
    for s in ("tell_someone", "watch_recovery_scams"):
        if picks and s not in ids:
            ids.append(s)
    ids.sort(key=lambda s: STEPS[s][0])
    key = ",".join(sorted(picks))
    if picks:
        store.x("INSERT OR IGNORE INTO recovery(device,playbook,done,started) VALUES(?,?,?,?)",
                (device, key, "[]", int(time.time())))
    return _render(store, device, key, ids)


def _render(store, device, key, ids):
    row = store.q("SELECT done FROM recovery WHERE device=? AND playbook=?", (device, key))
    done = set(json.loads(row[0]["done"])) if row else set()
    steps = [{"id": s, "title": STEPS[s][1], "detail": STEPS[s][2], "done": s in done,
              "urgent": STEPS[s][0] <= 2} for s in ids]
    return {"plan": key, "steps": steps, "remaining": sum(not s["done"] for s in steps)}


def mark(store, device: str, plan: str, step: str, done: bool = True) -> dict:
    row = store.q("SELECT done FROM recovery WHERE device=? AND playbook=?", (device, plan))
    if not row or step not in STEPS:
        return {"ok": False}
    cur = set(json.loads(row[0]["done"]))
    cur.add(step) if done else cur.discard(step)
    store.x("UPDATE recovery SET done=? WHERE device=? AND playbook=?", (json.dumps(sorted(cur)), device, plan))
    return build(store, device, plan.split(","))


def options() -> list[dict]:
    return [{"id": k, "label": v[0]} for k, v in PLAYBOOKS.items()]
