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
    # --- after a death in the family (estate scams) ---
    "estate_no_fees": (1, "Don't pay any 'estate fee' or 'release fee'", "Nobody has to pay a fee to receive an inheritance, release a policy or close an account. Anyone asking for one is a scammer, however official the letter looks."),
    "estate_debts": (2, "Don't pay a debt just because someone says it was theirs", "Ask for it in writing, with the account details. Family members are almost never responsible for a relative's debts. The executor pays real ones from the estate, not from your pocket."),
    "estate_obituary_calls": (2, "Expect calls and letters prompted by the obituary", "Scammers read death notices. Anyone who calls about 'your late husband's account', a 'final bill' or a 'surprise policy' gets one answer: 'Send it in writing to the executor.' Then hang up."),
    "estate_credit_bureaus": (3, "Tell the credit bureaus (the 'deceased' flag)", "Send a copy of the death certificate to Equifax, Experian and TransUnion and ask for a 'deceased — do not issue credit' flag. It stops anyone opening accounts in their name."),
    "estate_ssa": (3, "Make sure Social Security knows", "The funeral home usually reports it. Confirm by calling 800-772-1213. Any benefit paid after the death has to go back, so don't spend it."),
    "estate_accounts": (4, "Close or freeze their accounts and phone", "Banks, cards, utilities and the phone number. Keep the email address open for a few months but change its password — reset messages for everything else land there."),
    "estate_irs": (5, "Ask the IRS to lock their tax record", "Send IRS Form 56 (the executor notice) and a copy of the death certificate. A scammer who files a return in their name first would get the refund."),
    # --- property / deed fraud ---
    "deed_property_alert": (1, "Sign up for your county's property fraud alert (free)", "Madison County, AL: the Judge of Probate's 'Property Fraud Alert' emails you whenever a document is recorded against your name. Elsewhere, search for '<your county> property fraud alert' or call the county recorder's office. It takes five minutes."),
    "deed_check_record": (2, "Look up your own deed", "Search your name on the county recorder's website (or ask the office). Check that the owner shown is still you and nothing you don't recognise was recorded recently."),
    "deed_report": (3, "If a false deed was recorded, report it", "Tell the county recorder's office and the police, and call a real estate attorney. Also report it at ReportFraud.ftc.gov. Do not pay anyone who offers to 'clear your title' for a fee."),
    "deed_mail_watch": (5, "Watch the mail for tax and utility changes", "A sudden missing property-tax bill, or a utility notice about an account change, is often the first sign that someone is pretending to own your home."),
    # --- sextortion (written for a frightened teenager) ---
    "sx_not_your_fault": (0, "First: this is not your fault", "Someone lied to you to get this. It happens to thousands of people your age every year, and the people who do it are criminals. You are not in trouble. You are going to be okay."),
    "sx_dont_pay": (1, "Don't pay, and don't send anything else", "Paying never makes it stop. People who pay get asked again. Stop replying completely. Don't send more photos, money, gift cards or codes, whatever they threaten."),
    "sx_dont_delete": (1, "Don't delete anything", "Screenshot the messages, their profile, their username and any payment details they gave. It feels better to delete it all, but the evidence is what gets their account shut down and helps the police."),
    "sx_block_report_platform": (2, "Block them and report the account to the app", "Instagram, Snapchat, Discord, TikTok and the rest have a report option for exactly this. Report first, then block. Set your accounts to private for a while."),
    "sx_take_it_down": (2, "Use Take It Down to stop the pictures spreading", "takeitdown.ncmec.org is a free service for anyone under 18 (or who was under 18 in the pictures). It helps the big platforms find and remove the images without anyone seeing them. You don't have to give your name."),
    "sx_report_fbi": (3, "Report it to the FBI", "Go to tips.fbi.gov or call 1-800-CALL-FBI (1-800-225-5324). Also report it at report.cybertip.org (NCMEC). You will not be in trouble for reporting."),
    "sx_tell_adult": (3, "Tell one adult you trust", "A parent, a grandparent, an older sibling, a teacher, a coach. You don't have to tell everyone, just one person, so you aren't carrying this alone. If you want, start with someone in your Guardian circle."),
    "sx_crisis": (4, "If you feel like you can't cope, talk to someone right now", "Call or text 988 (the Suicide and Crisis Lifeline, free, 24 hours) or text HOME to 741741. The person on the other end has heard this before and will not judge you."),
}

# Playbooks here are complete on their own: the generic 'tell someone' / 'recovery scams' steps for adults who lost
# money would be the wrong voice (the sextortion steps already say who to tell, in a teenager's words).
STANDALONE = {"sextortion"}

PLAYBOOKS = {
    "paid_card": ("I paid with a debit or credit card", ["call_bank", "report_ftc", "tell_someone", "watch_recovery_scams"]),
    "paid_bank_app": ("I sent money with Zelle, Cash App, Venmo or my bank app", ["call_bank", "report_ftc", "report_ic3", "tell_someone", "watch_recovery_scams"]),
    "paid_gift_card": ("I paid with gift cards", ["gift_card_issuer", "report_ftc", "tell_someone", "watch_recovery_scams"]),
    "paid_wire": ("I sent a wire or used Western Union / MoneyGram", ["wire_recall", "call_bank", "report_ftc", "report_ic3", "police_report", "watch_recovery_scams"]),
    "paid_crypto": ("I paid with crypto or a Bitcoin ATM", ["crypto_report", "report_ic3", "report_ftc", "police_report", "watch_recovery_scams"]),
    "remote_access": ("I let someone control my computer", ["disconnect_device", "call_bank", "change_passwords", "email_recovery", "device_cleanup", "report_ftc"]),
    "gave_password": ("I gave out a password or a code", ["email_recovery", "change_passwords", "call_bank", "phone_carrier"]),
    "gave_ssn": ("I gave out my Social Security number", ["credit_freeze", "identity_theft", "call_bank", "phone_carrier", "report_ftc"]),
    "estate_scams": ("Someone in the family died and we're getting strange calls, bills or 'estate fee' letters",
                     ["estate_no_fees", "estate_debts", "estate_obituary_calls", "estate_credit_bureaus", "estate_ssa",
                      "estate_accounts", "estate_irs", "report_ftc"]),
    "deed_fraud": ("I'm worried someone could put my house in their name (deed fraud)",
                   ["deed_property_alert", "deed_check_record", "deed_report", "deed_mail_watch"]),
    "sextortion": ("Someone has private pictures of me and is threatening to share them",
                   ["sx_not_your_fault", "sx_dont_pay", "sx_dont_delete", "sx_block_report_platform", "sx_take_it_down",
                    "sx_report_fbi", "sx_tell_adult", "sx_crisis"]),
}


def build(store, device: str, picks: list[str]) -> dict:
    picks = [p for p in picks if p in PLAYBOOKS]
    ids = []
    for p in picks:
        for s in PLAYBOOKS[p][1]:
            if s not in ids:
                ids.append(s)
    if picks and not all(p in STANDALONE for p in picks):
        for s in ("tell_someone", "watch_recovery_scams"):
            if s not in ids:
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
    out = {"plan": key, "steps": steps, "remaining": sum(not s["done"] for s in steps)}
    if key and set(key.split(",")) <= STANDALONE:
        out["tone"] = "teen"
        out["opening"] = ("Take a breath. You did the right thing opening this. Go through the steps in order; "
                          "the first two matter most.")
    return out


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
