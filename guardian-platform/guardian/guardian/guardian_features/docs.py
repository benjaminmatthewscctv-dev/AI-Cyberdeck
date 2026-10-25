"""Letters, bills and tax season — paper scams aimed at older adults.

A photographed or pasted letter is judged against what the real agency actually
does (AGENCY_FACTS): how it contacts people, what it never asks for, and its real
phone number. A letter that carries a different number, or wants gift cards,
crypto or a wire, is a scam every time — those are hard findings the AI may not
soften.

Also here: the household's known payees (so a "we've changed our bank details"
letter can be checked against what is already on file), a small check log that
catches washed or altered checks when the cleared amount differs, and the
January–April tax-season checklist that the weekly brief leads with.

Privacy: payee names and check amounts are things the person chose to write
down; letter text is never stored, only the score and category.
"""
from __future__ import annotations

import datetime as dt
import re
import time

from fastapi import Body, Depends, HTTPException

from . import people as people_mod
from .checker import ADVICE, URL_RE, level, score_link_host, score_text

SCHEMA = """
CREATE TABLE IF NOT EXISTS payees (
    id INTEGER PRIMARY KEY AUTOINCREMENT, household TEXT NOT NULL, name TEXT NOT NULL,
    phone TEXT, account_last4 TEXT, note TEXT, added INTEGER);
CREATE TABLE IF NOT EXISTS check_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, household TEXT NOT NULL, device TEXT, payee TEXT NOT NULL,
    amount REAL NOT NULL, date TEXT, written INTEGER, cleared_amount REAL, cleared_ts INTEGER,
    mismatch INTEGER DEFAULT 0);
"""

# What the real organisation does. `phones` are the ONLY numbers a genuine letter would carry;
# an empty list means "it varies — use the number on your own statement / card".
AGENCY_FACTS = {
    "irs": {
        "label": "the IRS", "match": r"\b(irs|internal revenue|tax(es)? (owed|due|debt|bill)|back taxes|1040|tax refund)\b",
        "phones": ["800-829-1040"], "site": "irs.gov",
        "contact": "The real IRS starts with a letter in the mail and gives you time to respond. "
                   "It never calls, texts or emails first.",
        "never": ["gift cards", "crypto", "a wire", "immediate payment over the phone", "threats of arrest or deportation",
                  "a text message link"],
        "real_number_hint": "Call the IRS yourself at 800-829-1040 and ask whether this letter is theirs.",
    },
    "ssa": {
        "label": "Social Security", "match": r"\b(social security|ssa\b|ssn\b|social security number)",
        "phones": ["800-772-1213"], "site": "ssa.gov",
        "contact": "Social Security contacts you by mail or through your my Social Security account. "
                   "A Social Security number is never 'suspended' or 'cancelled'.",
        "never": ["gift cards", "crypto", "a wire", "moving your money to 'protect' it", "threats of arrest",
                  "suspending your number"],
        "real_number_hint": "Call Social Security yourself at 800-772-1213 before you do anything.",
    },
    "medicare": {
        "label": "Medicare", "match": r"\b(medicare|cms\b|medicare card|part [abd]\b)",
        "phones": ["800-633-4227"], "site": "medicare.gov",
        "contact": "Medicare writes to you. It never calls to offer a 'new card', free equipment or a refund, "
                   "and it never asks for your Medicare number to 'verify' it.",
        "never": ["gift cards", "crypto", "a wire", "your Medicare number over the phone", "a fee for a new card"],
        "real_number_hint": "Call 1-800-MEDICARE (800-633-4227) and ask whether this is really from them.",
    },
    "dmv": {
        "label": "the DMV", "match": r"\b(dmv|department of motor vehicles|driver'?s? licen[cs]e|vehicle registration|license (renewal|suspension))\b",
        "phones": [], "site": "your state's official DMV website (ends in .gov)",
        "contact": "The DMV sends renewal notices by mail. It never texts a payment link or asks to be paid by phone.",
        "never": ["gift cards", "crypto", "a wire", "a text message link", "immediate payment"],
        "real_number_hint": "Use the phone number on your state's DMV website (it ends in .gov), not the one in the letter.",
    },
    "mortgage_servicer": {
        "label": "your mortgage servicer", "match": r"\b(mortgage|servicer|servicing (has been )?transferred|loan (has been )?(sold|transferred)|escrow)\b",
        "phones": [], "site": "the website on your monthly statement",
        "contact": "When a mortgage is transferred, BOTH the old and the new servicer must write to you, and your old "
                   "payment still counts for 60 days. Nobody is in a hurry.",
        "never": ["gift cards", "crypto", "a wire to a new account without a matching letter from your old servicer",
                  "payment by phone today"],
        "real_number_hint": "Call your current servicer at the number on your last statement and ask if your loan moved.",
    },
    "utility": {
        "label": "your utility company", "match": r"\b(electric(ity)?|power company|gas bill|water bill|utility|disconnect(ion)?|shut[- ]?off)\b",
        "phones": [], "site": "the website on your bill",
        "contact": "Utilities send several written notices before any disconnection and take ordinary payments on "
                   "their own website or by mail.",
        "never": ["gift cards", "crypto", "a wire", "same-day shut-off threats", "a prepaid card"],
        "real_number_hint": "Call the number printed on your actual bill, not the one in this notice.",
    },
    "toll": {
        "label": "the toll authority", "match": r"\b(toll|e-?zpass|sunpass|fastrak|turnpike|i-?pass|peach pass)\b",
        "phones": [], "site": "your toll account's official website",
        "contact": "Toll agencies bill by mail with your plate number and give weeks to pay. They don't text links.",
        "never": ["gift cards", "crypto", "a wire", "a text message link", "a 'final notice' within hours"],
        "real_number_hint": "Log in to your toll account directly or call the number on your last toll statement.",
    },
    "invoice": {
        "label": "the company that sent the invoice", "match": r"\b(invoice|amount due|past due|remit(tance)?|subscription renew(al|ed)|order (confirmation|#)|auto-?renew)\b",
        "phones": [], "site": "the company's own website",
        "contact": "A real invoice is for something you ordered, from a company you know, with the details you expect.",
        "never": ["gift cards", "crypto", "a wire to a 'new' account", "a phone call to 'cancel' a charge"],
        "real_number_hint": "If you don't recognise it, don't call the number on it. Look the company up yourself.",
    },
}

US_PHONE = re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?\(?(8(?:00|33|44|55|66|77|88)|[2-9]\d{2})\)?[\s.-]?(\d{3})[\s.-]?(\d{4})(?!\d)")

# (weight, label, regex, hard) — letter-specific tells on top of checker.TEXT_SIGNALS
DOC_SIGNALS = [
    (60, "Wants payment by gift card, crypto or wire — no agency or company ever does", r"\b(gift ?cards?|prepaid (debit )?card|bitcoin|crypto|btc|wire transfer|western union|moneygram|cash ?app|zelle|venmo)\b", True),
    (45, "Says your Social Security number is suspended — that never happens", r"\b(ssn|social security number|number) (has been |is |was )?(suspended|cancelled|canceled|blocked|frozen)\b", True),
    (30, "Threatens arrest, a warrant or deportation", r"\b(arrest|warrant|deport|prosecut|police|sheriff|seiz(e|ure))", False),
    (25, "Demands immediate or same-day payment", r"\b(immediate(ly)?|within (24|48) hours|today|same[- ]day|by end of (the )?day|final (notice|warning)|last chance)\b", False),
    (20, "Asks you to call a number to 'avoid' something bad", r"\bcall (us |this number |now |immediately )?.{0,40}\b(to avoid|before|or (your|we))\b", False),
    (20, "Asks you to scan a QR code to pay or verify", r"\b(scan (the|this) (qr|code)|qr code)\b", False),
    (25, "Says to send payments to a new account or address", r"\b(new (bank|account|payment|remittance|routing) (details|address|number|information)|updated (bank|payment|remittance) (details|information)|payments? (should|must) now be (sent|made) to)\b", False),
    (20, "Wants your Medicare, Social Security or account number back", r"\b(provide|confirm|verify|send)\b.{0,30}\b(medicare number|social security number|ssn|account number|date of birth)\b", False),
    (15, "Offers a refund or 'overpayment' back to you", r"\b(refund|overpayment|owed to you|rebate|reimburse)\b", False),
    (15, "A fee for something that is free", r"\b(fee|charge|cost)\b.{0,40}\b(new (medicare )?card|ip pin|replacement card|processing)\b", False),
]

# #21 the closing-wire guard: a home purchase is the one time an ordinary person wires a life's savings, and the
# "we've updated our wiring instructions" email the day before closing is how it is stolen. Any one of these phrases
# next to the word "wire" is a hard stop.
CLOSING_WIRE_LABEL = "Changed wiring instructions around a closing — this is how home-buyers lose everything"
CLOSING_WIRE_RE = re.compile(r"\b(updated|new|revised|changed|corrected) (wiring|wire) instructions\b|\bchanged our bank\b|"
                             r"\bclosing (funds|costs?|money|payment)\b|\btitle (company|agent|office)\b|\bescrow (officer|agent)\b|"
                             r"\bsettlement (statement|funds|agent)\b|\bearnest money\b|\bdown ?payment\b", re.I)
CLOSING_WIRE_ADVICE = ("Stop. Do not send the wire. Call the title company on the number from your original contract or "
                       "closing paperwork — not a number from this message — and read the account details to them. "
                       "Then check the payee in Guardian.")

# #22 Explanation of Benefits / Medicare Summary Notice: the fraud here is not the letter, it is a charge on it for
# something you never had (medical identity theft). The letter is read for providers, dates and amounts so the person
# can check them against their own calendar.
EOB_PROVIDER_RE = re.compile(r"\b((?:[Dd]r\.?|[Dd]octor)\s+[A-Z][a-zA-Z'-]+(?:\s+[A-Z][a-zA-Z'-]+)?|"
                             r"[A-Z][A-Za-z&'.-]*(?:\s+[A-Z][A-Za-z&'.-]*){0,4}\s+(?:Clinic|Hospital|Medical (?:Center|Group|Associates|Supply)|"
                             r"Health(?:care)?(?: System)?|Pharmacy|Laboratory|Labs?|Imaging|Radiology|Orthopedics|Cardiology|"
                             r"Physical Therapy|Urgent Care|Family Practice|Surgery Center|Durable Medical|DME|Ambulance|Home Health)\b|"
                             r"[A-Z][a-zA-Z'-]+,?\s+(?:MD|DO|NP|PA-C|DDS|DPM)\b)")
EOB_DATE_RE = re.compile(r"\b(\d{1,2}/\d{1,2}/\d{2,4}|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.? \d{1,2},? \d{4})\b", re.I)
EOB_AMOUNT_RE = re.compile(r"\$\s?\d{1,3}(?:,\d{3})*(?:\.\d{2})?")
EOB_PROMPTS = [
    "Were you actually seen by each provider listed, on each date shown? Check your calendar or appointment cards.",
    "Does every service match what happened — the same body part, the same test, the same kind of visit?",
    "Was any equipment listed (a back brace, a knee brace, a wheelchair, diabetic supplies) that you never received or never asked for?",
    "Is there a genetic test, a COVID test or a lab you don't remember having?",
    "Are there doctors or clinics you have never heard of, or in a town you have never been to?",
    "Did anyone call or come to the door offering 'free' medical equipment or a 'free' test and ask for your Medicare number?",
]
EOB_ADVICE = ("A statement like this is not a bill. Read each line against your own memory. If anything is wrong, call "
              "1-800-MEDICARE (800-633-4227), the number on your Medicare card, not a number printed on the letter; "
              "for a private plan, use the number on your plan card. Then ask Medicare for a new number if someone else used yours.")
EOB_RE = re.compile(r"\b(explanation of benefits|eob\b|medicare summary notice|msn\b|this is not a bill|amount (medicare|plan|we) paid|"
                    r"you may be billed|claims? (number|processed|summary))", re.I)

KIND_HINTS = {
    "servicer_change": "A loan transfer always comes with two letters — one from the old servicer, one from the new. "
                       "Call the old one at the number on your last statement before you change where you pay.",
    "invoice": "Match it against something you actually ordered. If you don't recognise it, don't call the number on it.",
    "check": "If a check you wrote was changed, call your bank's fraud line today and freeze the account.",
    "eob": EOB_ADVICE,
    "letter": None,
}


def closing_wire(text: str) -> bool:
    """A wire-related change of instructions around a home closing: 'wire' plus one of the closing phrases."""
    t = text or ""
    return bool(re.search(r"\bwir(e|ing)\b", t, re.I) and CLOSING_WIRE_RE.search(t))


def eob_review(text: str, extracted: dict | None = None) -> dict:
    """What a person needs to check an Explanation of Benefits line by line. Nothing here is stored."""
    text = text or ""
    providers = [" ".join(m.split()) for m in EOB_PROVIDER_RE.findall(text)]
    dates = [d for d in EOB_DATE_RE.findall(text)]
    amounts = EOB_AMOUNT_RE.findall(text)
    ex = extracted or {}
    for a in ex.get("amounts") or []:
        amounts.append(str(a))
    providers = list(dict.fromkeys(p.strip(" ,.") for p in providers if p.strip()))[:12]
    dates = list(dict.fromkeys(dates))[:20]
    amounts = list(dict.fromkeys(a.replace(" ", "") for a in amounts))[:20]
    return {"providers": providers, "dates": dates, "amounts": amounts, "prompts": list(EOB_PROMPTS),
            "advice": EOB_ADVICE, "category": "medical_identity", "medicare_number": "800-633-4227",
            "looks_like_eob": bool(EOB_RE.search(text))}


def find_agency(text: str, extracted: dict | None = None) -> str | None:
    t = text.lower()
    for key, f in AGENCY_FACTS.items():
        if key != "invoice" and re.search(f["match"], t, re.I):
            return key
    claimed = ((extracted or {}).get("agency") or "").lower()
    if claimed:
        for key, f in AGENCY_FACTS.items():
            if re.search(f["match"], claimed, re.I):
                return key
    return "invoice" if re.search(AGENCY_FACTS["invoice"]["match"], t, re.I) else None


def phones_in(text: str, extracted: dict | None = None) -> list[str]:
    found = [f"{a}-{b}-{c}" for a, b, c in US_PHONE.findall(text)]
    for p in (extracted or {}).get("phones") or []:
        m = US_PHONE.search(str(p))
        if m:
            found.append("-".join(m.groups()))
    return list(dict.fromkeys(found))


def score(text: str, extracted: dict | None = None, kind: str = "letter") -> dict:
    """Rules-only verdict on a letter, bill or notice. `extracted` is vision.extract()'s dict, if any."""
    text = (text or "")[:12000]
    t = text.lower()
    agency = find_agency(text, extracted)
    facts = AGENCY_FACTS.get(agency) if agency else None
    reasons, sc, hard = [], 0, False

    # the phone-number test: a genuine IRS/SSA/Medicare letter only ever carries the real number
    # (not for an EOB: a private Medicare plan's statement rightly carries the plan's own number)
    phones = phones_in(text, extracted)
    if facts and facts["phones"] and phones and kind != "eob":
        if not any(p in facts["phones"] for p in phones):
            reasons.append(f"The phone number in it is not {facts['label']}'s real number ({facts['phones'][0]})")
            sc += 60
            hard = True
    for w, label, rx, is_hard in DOC_SIGNALS:
        if re.search(rx, t, re.I | re.M):
            reasons.append(label)
            sc += w
            hard = hard or is_hard
    # borrow the message cues (urgency, remote tools, codes...) without double-counting payment ones
    msg = score_text(text)
    for lab in msg["reasons"]:
        if lab not in reasons and not any(k in lab for k in ("gift card", "payment app", "arrest", "urgency", "government")):
            reasons.append(lab)
    sc += max(0, msg["score"] - 50) if msg["score"] > 50 else msg["score"] // 3
    hard = hard or msg["hard"]

    # links: a .gov agency never sends you to a throwaway domain
    for u in URL_RE.findall(text)[:5] + list((extracted or {}).get("links") or [])[:5]:
        lv = score_link_host(u)
        if lv["score"]:
            reasons += [x for x in lv["reasons"] if x not in reasons]
            sc += lv["score"]
    if facts and facts["site"].endswith(".gov") and re.search(r"\.(com|net|top|xyz|site|online|info)\b", t):
        if "Links to a website that is not the agency's .gov site" not in reasons:
            reasons.append("Links to a website that is not the agency's .gov site")
            sc += 15

    if (extracted or {}).get("payment_methods"):
        pm = " ".join(str(x).lower() for x in extracted["payment_methods"])
        if re.search(r"gift|crypto|bitcoin|wire|zelle|cash ?app|venmo|prepaid", pm) and not hard:
            reasons.append("Wants payment by gift card, crypto or wire — no agency or company ever does")
            sc += 60
            hard = True
    if kind == "servicer_change" and sc < 40:
        reasons.append("A change of where you send payments is the classic set-up for a fake-servicer scam")
        sc += 25
    if kind == "invoice" and not agency:
        agency, facts = "invoice", AGENCY_FACTS["invoice"]
    wire_stop = closing_wire(text)
    if wire_stop:
        reasons.insert(0, CLOSING_WIRE_LABEL)
        hard = True

    sc = 100 if hard else min(100, sc)
    lvl = level(sc)
    category = ("closing_wire_fraud" if wire_stop
                else "medical_identity" if kind == "eob"
                else "agency_impersonation" if facts and agency not in ("invoice", "mortgage_servicer", "utility", "toll") and sc >= 40
                else "servicer_change_fraud" if (kind == "servicer_change" or agency == "mortgage_servicer") and sc >= 40
                else "fake_invoice" if agency in ("invoice", "utility", "toll") and sc >= 40
                else "check_fraud" if kind == "check" and sc >= 40
                else "document" if sc < 40 else "suspicious_document")
    what_real = (f"{facts['contact']} {facts['label'][0].upper()}{facts['label'][1:]} "
                 f"never asks for {_join(facts['never'][:3])}." if facts else
                 "Real organisations give you time, accept ordinary payment methods, and are happy for you to call "
                 "them back on a number you look up yourself.")
    if lvl == "scam_likely":
        advice = (facts["real_number_hint"] if facts else
                  "Don't pay or call the number on it. Look the organisation up yourself and ask.")
        advice = "Don't pay or reply. " + advice
    elif lvl == "caution":
        advice = KIND_HINTS.get(kind) or (facts["real_number_hint"] if facts else ADVICE["caution"])
    else:
        advice = KIND_HINTS.get(kind) or (ADVICE["looks_ok_flags"] if reasons else
                                          "Nothing in this letter stands out. If it asks for money, pay the way you usually do.")
    out = {"score": sc, "level": lvl, "category": category, "reasons": reasons[:8], "advice": advice,
           "hard": hard, "agency": agency, "what_real_agency_does": what_real}
    if wire_stop:
        out["advice"] = CLOSING_WIRE_ADVICE
        out["suggest"] = "verify_payee"
        out["what_real_agency_does"] = ("A real title company never changes its wiring instructions by email or text at the "
                                        "last minute. If anything about where to send the money changes, they expect you to call.")
    if kind == "eob":
        out["eob"] = eob_review(text, extracted)
        if not wire_stop:
            out["advice"] = EOB_ADVICE
    return out


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " or " + items[-1]


async def with_ai(ai, verdict: dict, text: str) -> dict:
    """Second opinion from the AI node when the rules are unsure (raise freely, lower a little, never a hard one)."""
    if ai and getattr(ai, "available", lambda: False)() and 10 <= verdict["score"] < 90:
        from .ai import merge
        opinion = await ai.judge("Is this letter, bill or notice a scam? The person photographed or pasted it.", text)
        out = merge(verdict, opinion)
        out["level"] = level(out["score"])
        return out
    verdict.setdefault("ai", False)
    return verdict


# ---------------- tax season ----------------
TAX_CHECKLIST = [
    "Get an IRS Identity Protection PIN at irs.gov/ippin — then nobody can file a return in your name.",
    "File early. A scammer who files first gets your refund.",
    "The IRS starts with a letter in the mail. A call, text or email that comes first is not the IRS.",
    "No tax bill is ever paid with gift cards, crypto or a wire. Real payments go through irs.gov/payments.",
    "A 'preparer' who wants your refund sent to their account, or won't sign the return, is a scammer.",
    "Keep your Social Security number off the phone unless you made the call to a number you looked up.",
]
OFF_SEASON_CHECKLIST = [
    "An IRS Identity Protection PIN (irs.gov/ippin) protects you all year — set one up before January.",
    "The IRS never calls, texts or emails first. Hang up and call 800-829-1040 if you're unsure.",
]
# All-year items with an id, so a phone or the family page can tick them off (accounts.py has the same shape).
PROPERTY_ALERT_TEXT = ("Sign up for your county's free property fraud alert so you hear the moment a document is recorded "
                       "against your home (Madison County, AL: the Probate Office's 'Property Fraud Alert'; elsewhere search "
                       "'<your county> property fraud alert').")
YEAR_ROUND_ITEMS = [
    {"id": "property_alert_enrolled", "text": PROPERTY_ALERT_TEXT, "playbook": "deed_fraud"},
]
TAX_LEAD = ("It's tax season: fake IRS calls, texts and 'refund' emails peak now. The IRS starts with a letter "
            "and never asks for gift cards or a wire. Unsure? Call 800-829-1040.")


def season(now: dt.date | dt.datetime | float | None = None) -> dict:
    """January–April is tax season: the brief leads with it and the checklist changes."""
    if now is None:
        d = dt.date.today()
    elif isinstance(now, (int, float)):
        d = dt.date.fromtimestamp(now)
    elif isinstance(now, dt.datetime):
        d = now.date()
    else:
        d = now
    tax = 1 <= d.month <= 4
    return {"tax_season": tax, "checklist": list(TAX_CHECKLIST if tax else OFF_SEASON_CHECKLIST) + [i["text"] for i in YEAR_ROUND_ITEMS],
            "items": [dict(i) for i in YEAR_ROUND_ITEMS], "lead": TAX_LEAD if tax else None}


# ---------------- known payees ----------------
def _norm_name(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _digits(s: str | None) -> str:
    d = re.sub(r"\D", "", s or "")
    return d[1:] if len(d) == 11 and d.startswith("1") else d


def _row(r) -> dict:
    return {"id": r["id"], "name": r["name"], "phone": r["phone"], "account_last4": r["account_last4"],
            "note": r["note"], "added": r["added"]}


def list_payees(store, household: str) -> list[dict]:
    return [_row(r) for r in store.q("SELECT * FROM payees WHERE household=? ORDER BY name", (household,))]


def add_payee(store, household: str, name: str, phone: str | None = None, account_last4: str | None = None,
              note: str | None = None) -> dict:
    name = (name or "").strip()[:80]
    if not name:
        raise ValueError("A payee needs a name")
    last4 = _digits(account_last4)[-4:] if account_last4 else None
    pid = store.x("INSERT INTO payees(household,name,phone,account_last4,note,added) VALUES(?,?,?,?,?,?)",
                  (household, name, (phone or "").strip()[:30] or None, last4, (note or "").strip()[:200] or None,
                   int(time.time())))
    return _row(store.q("SELECT * FROM payees WHERE id=?", (pid,))[0])


def delete_payee(store, household: str, pid: int) -> bool:
    before = store.q("SELECT 1 FROM payees WHERE id=? AND household=?", (pid, household))
    store.x("DELETE FROM payees WHERE id=? AND household=?", (pid, household))
    return bool(before)


def verify_payee(store, household: str, name: str, phone: str | None = None,
                 account_last4: str | None = None) -> dict:
    """Is this payee already on file, and do the details match what was written down?"""
    want = _norm_name(name)
    match = None
    for p in list_payees(store, household):
        have = _norm_name(p["name"])
        if want and have and (want == have or want in have or have in want):
            match = p
            break
    if not match:
        return {"known": False, "changed": [],
                "advice": "This payee isn't on your list yet. Before paying, call them on a number you look up "
                          "yourself — not one from the letter — and then add them here."}
    changed = []
    if phone and match["phone"] and _digits(phone) != _digits(match["phone"]):
        changed.append("phone")
    if account_last4 and match["account_last4"] and _digits(account_last4)[-4:] != match["account_last4"]:
        changed.append("account_last4")
    if not changed:
        advice = f"{match['name']} is on your list and the details match. Pay the way you usually do."
    elif "phone" in changed:
        advice = (f"The phone number is different from what you have on file. Call the number you already have "
                  f"on file: {match['phone']}. Don't use the new one until they confirm it.")
    else:
        advice = ("The account number is different from what you have on file. Call them on the number you "
                  f"already have ({match['phone'] or 'on your statement'}) before sending any payment.")
    return {"known": True, "changed": changed, "advice": advice, "payee": match}


# ---------------- check log ----------------
CHECK_REMINDER = ("Write checks with a gel pen — the ink can't be washed off — and hand them to a clerk inside "
                  "the post office rather than dropping them in a blue box.")


def _check_row(r) -> dict:
    return {"id": r["id"], "payee": r["payee"], "amount": r["amount"], "date": r["date"], "written": r["written"],
            "cleared_amount": r["cleared_amount"], "cleared_ts": r["cleared_ts"], "mismatch": bool(r["mismatch"]),
            "open": r["cleared_ts"] is None}


def add_check(store, household: str, device: str | None, payee: str, amount: float, date: str | None = None) -> dict:
    payee = (payee or "").strip()[:80]
    if not payee:
        raise ValueError("Who is the check made out to?")
    amount = round(float(amount), 2)
    if amount <= 0:
        raise ValueError("The amount needs to be more than zero")
    cid = store.x("INSERT INTO check_log(household,device,payee,amount,date,written) VALUES(?,?,?,?,?,?)",
                  (household, device, payee, amount, (date or "").strip()[:20] or None, int(time.time())))
    return _check_row(store.q("SELECT * FROM check_log WHERE id=?", (cid,))[0])


def list_checks(store, household: str, limit: int = 100) -> dict:
    rows = store.q("SELECT * FROM check_log WHERE household=? ORDER BY written DESC, id DESC LIMIT ?", (household, limit))
    return {"checks": [_check_row(r) for r in rows], "reminder": CHECK_REMINDER}


def cleared(store, household: str, cid: int, amount: float) -> dict | None:
    """The check came back cleared for `amount`. A different figure means it was washed or altered."""
    rows = store.q("SELECT * FROM check_log WHERE id=? AND household=?", (cid, household))
    if not rows:
        return None
    r = rows[0]
    amount = round(float(amount), 2)
    mismatch = abs(amount - float(r["amount"])) > 0.005
    store.x("UPDATE check_log SET cleared_amount=?, cleared_ts=?, mismatch=? WHERE id=?",
            (amount, int(time.time()), int(mismatch), cid))
    out = _check_row(store.q("SELECT * FROM check_log WHERE id=?", (cid,))[0])
    out["message"] = (f"The check to {r['payee']} was written for ${r['amount']:,.2f} but cleared for ${amount:,.2f}. "
                      "Call your bank's fraud line today and ask them to freeze the account."
                      if mismatch else "That matches what you wrote. All good.")
    return out


# ---------------- family summary ----------------
def summary(store, household: str) -> dict:
    s = season()
    return {"payees": store.q("SELECT COUNT(*) n FROM payees WHERE household=?", (household,))[0]["n"],
            "checks_open": store.q("SELECT COUNT(*) n FROM check_log WHERE household=? AND cleared_ts IS NULL",
                                   (household,))[0]["n"],
            "checks_mismatched": store.q("SELECT COUNT(*) n FROM check_log WHERE household=? AND mismatch=1",
                                         (household,))[0]["n"],
            "tax_season": s["tax_season"], "checklist": s["checklist"]}


# ---------------- routes ----------------
def mount(r, deps: dict):
    store, ai, notify = deps["store"], deps["ai"], deps["notify"]
    device_auth, household_of = deps["device_auth"], deps["household_of"]
    store.ensure(SCHEMA)

    @r.post("/api/f/docs/check")
    async def docs_check(body: dict = Body(...), device: str = Depends(device_auth)):
        text = str(body.get("text", "")).strip()
        if not text:
            raise HTTPException(400, "Paste the letter's text first")
        kind = str(body.get("kind", "letter"))
        if kind not in KIND_HINTS:
            kind = "letter"
        if kind == "letter" and EOB_RE.search(text):
            kind = "eob"                                     # a Medicare statement pasted as "a letter" gets the line-by-line view
        store.touch_device(device)
        v = score(text, None, kind)
        v = await with_ai(ai, v, text)
        v["kind"] = kind
        store.log_check(device, "docs", v)
        v.pop("hard", None)
        return v

    @r.get("/api/f/payees")
    async def payees_list(device: str = Depends(device_auth)):
        return {"payees": list_payees(store, household_of(device))}

    # a caregiver (#23) may read the payee list but never add to or remove from it
    no_caregiver_add = people_mod.caregiver_guard(deps, "add_payee")
    no_caregiver_remove = people_mod.caregiver_guard(deps, "remove_payee")
    # Part 8: a phone with a fingerprint key confirms payee changes (X-Guardian-Presence); without one it works as before
    from . import identity as identity_mod
    payee_presence = identity_mod.require_presence(deps, "payee_change")

    @r.post("/api/f/payees")
    async def payees_add(body: dict = Body(...), device: str = Depends(device_auth), _g=Depends(no_caregiver_add),
                         pres: dict = Depends(payee_presence)):
        try:
            p = add_payee(store, household_of(device), str(body.get("name", "")), body.get("phone"),
                          body.get("account_last4"), body.get("note"))
        except ValueError as e:
            raise HTTPException(400, str(e))
        identity_mod.record_presence(store, pres, f"payee {p.get('name', '')}", "added")
        return {"ok": True, "payee": p, "presence": pres["presence"]}

    @r.delete("/api/f/payees/{pid}")
    async def payees_del(pid: int, device: str = Depends(device_auth), _g=Depends(no_caregiver_remove),
                         pres: dict = Depends(payee_presence)):
        if not delete_payee(store, household_of(device), pid):
            raise HTTPException(404, "That payee isn't on the list")
        identity_mod.record_presence(store, pres, "a known payee", "removed")
        return {"ok": True, "presence": pres["presence"]}

    @r.post("/api/f/docs/verify_payee")
    async def verify(body: dict = Body(...), device: str = Depends(device_auth)):
        name = str(body.get("name", "")).strip()
        if not name:
            raise HTTPException(400, "Who is the payment to?")
        return verify_payee(store, household_of(device), name, body.get("phone"), body.get("account_last4"))

    @r.post("/api/f/checks")
    async def checks_add(body: dict = Body(...), device: str = Depends(device_auth)):
        try:
            c = add_check(store, household_of(device), device, str(body.get("payee", "")),
                          float(body.get("amount", 0) or 0), body.get("date"))
        except (ValueError, TypeError) as e:
            raise HTTPException(400, str(e) if isinstance(e, ValueError) and str(e) else "Enter the amount as a number")
        return {"ok": True, "check": c, "reminder": CHECK_REMINDER}

    @r.get("/api/f/checks")
    async def checks_list(device: str = Depends(device_auth)):
        return list_checks(store, household_of(device))

    @r.post("/api/f/checks/{cid}/cleared")
    async def checks_cleared(cid: int, body: dict = Body(...), device: str = Depends(device_auth)):
        try:
            amount = float(body.get("amount"))
        except (TypeError, ValueError):
            raise HTTPException(400, "Enter the amount the check cleared for")
        out = cleared(store, household_of(device), cid, amount)
        if out is None:
            raise HTTPException(404, "That check isn't in the log")
        if out["mismatch"]:
            await notify(device, "check_fraud", out["message"], escalate=True)
        return out

    @r.get("/api/f/docs/season")
    async def docs_season(device: str = Depends(device_auth)):
        return season()
