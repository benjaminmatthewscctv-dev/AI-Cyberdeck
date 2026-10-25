"""Household-only lookups (Part 8B, module F): the consent layer that lets one family member run My exposure checks
for another — only when that person agreed, and never for anyone outside the household.

  * No free-text subject anywhere. The subject is a circle member id picked from GET /api/f/covered/people; anything
    else (a name, someone in another household) is a 404.
  * Consent is per requester ("who may check me"), granted from the subject's own phone with a presence token
    ("covered_consent"), and revocable any time from that phone (revoking needs no fingerprint). Two exceptions, both
    narrow: a parent (circle role owner) may agree for a member marked as a child, and a caregiver or verifier the
    member gave power of attorney (POA) to may agree for that member. Nobody can agree for another adult.
  * "Who is a child" is set by an owner from their own phone with presence; the marked member is told and may clear
    it from their own phone. POA is granted only from the member's own phone with presence.
  * A lookup (start a scan, view results, the people-search link-out list, the photo check link-outs) needs a valid
    consent, a presence token from the requester ("covered_lookup"), and uses proven identifiers only (exposure.py's
    `verified` flag: an email confirmed by code or the connected mailbox; other kinds entered on the member's own
    phone). People-search stays link-out only: the links are built in the reply and never fetched by Guardian.
  * The subject is told about every lookup ("Mom ran an exposure check on you, 3:12 pm"), and every lookup is written
    to the identity ledger for both people.
  * Limits: 3 lookups a day per requester per subject (lookups by the same person within 10 minutes count as one).
    Alarms (escalated to the subject and the household's owners): one person checked again and again, a member added
    and looked up within 24 hours, consent granted and used within minutes from a new device.
  * Legacy: exposure.py's old "Let my circle check my exposure" switch (exposure_consent.circle_ok = 1) becomes a
    consent for every verifier; the member is told once that they can narrow it. The old switch keeps working.

Routes (bearer device token; everything is scoped to the caller's household):
    GET  /api/f/covered/people      -> {me: {member, label, role, minor}, people: [{member, label, role, minor,
                                        i_may_check, they_may_check_me, i_can_agree_for, poa_to_them, poa_from_them}],
                                        limits: {lookups_per_day, session_minutes}}
    GET  /api/f/covered/consent     -> {member, consents: [...], minor, poa: [...], for_others: [...], notice}
    POST /api/f/covered/consent     {requester: <member id>|"verifiers"|"all", allow: bool, subject?: <member id>}
                                    allow=true needs presence "covered_consent" (X-Guardian-Presence)
    POST /api/f/covered/minor       {member, minor: bool}        presence "covered_consent"
    POST /api/f/covered/poa         {caregiver, on: bool} | {elder, on: false}   presence "covered_consent"
    GET  /api/f/covered/lookups?days=   -> {mine: [...], of_me: [...], days}
    GET  /api/f/covered/photos?member=  reverse image search link-outs (a lookup when member is someone else)
The exposure routes call allowed() for "another member": GET /api/f/exposure?member=, POST /api/f/exposure/scan
{member}, GET /api/f/exposure/brokers?member=.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Callable

from fastapi import Body, Depends, Header, HTTPException
from fastapi.responses import JSONResponse

from .common import call, household_for

log = logging.getLogger("guardian.features.covered")

SCHEMA = """
CREATE TABLE IF NOT EXISTS covered_consent (
    id INTEGER PRIMARY KEY AUTOINCREMENT, household TEXT NOT NULL, subject TEXT NOT NULL, requester TEXT NOT NULL,
    granted_by TEXT NOT NULL, how TEXT NOT NULL, ts INTEGER NOT NULL, revoked_ts INTEGER, revoked_by TEXT);
CREATE INDEX IF NOT EXISTS covered_consent_subject ON covered_consent(subject, revoked_ts);
CREATE TABLE IF NOT EXISTS covered_minor (
    member TEXT PRIMARY KEY, household TEXT NOT NULL, set_by TEXT NOT NULL, ts INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS covered_poa (
    elder TEXT NOT NULL, caregiver TEXT NOT NULL, household TEXT NOT NULL, ts INTEGER NOT NULL,
    PRIMARY KEY (elder, caregiver));
CREATE TABLE IF NOT EXISTS covered_lookups (
    id INTEGER PRIMARY KEY AUTOINCREMENT, household TEXT NOT NULL, requester TEXT NOT NULL, subject TEXT NOT NULL,
    what TEXT NOT NULL, ts INTEGER NOT NULL, session INTEGER, presence INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS covered_lookups_pair ON covered_lookups(requester, subject, ts);
CREATE INDEX IF NOT EXISTS covered_lookups_subject ON covered_lookups(subject, ts);
CREATE TABLE IF NOT EXISTS covered_alarms (
    id INTEGER PRIMARY KEY AUTOINCREMENT, household TEXT NOT NULL, kind TEXT NOT NULL, subject TEXT NOT NULL,
    requester TEXT NOT NULL, ts INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS covered_notices (
    member TEXT NOT NULL, kind TEXT NOT NULL, created INTEGER NOT NULL, sent_ts INTEGER, PRIMARY KEY (member, kind));
"""

DAY = 86400
WILDCARD = "*"                          # requester row meaning "every verifier in the circle" (the legacy switch)
LOOKUPS_PER_DAY = 3                     # per requester per subject, rolling 24 h
SESSION_S = 10 * 60                     # lookups by the same person within 10 minutes count as one
SUBJECT_BUSY = 5                        # lookups of one person by anyone in 24 h -> alarm
NEW_MEMBER_S = DAY                      # "a member added and looked up within 24 h"
QUICK_USE_S = 10 * 60                   # "consent granted and used within minutes ..."
NEW_DEVICE_S = 7 * DAY                  # "... from a new device"
LOOKUP_KEEP_S = 400 * DAY
ALARM_KEEP_S = 400 * DAY
POA_ROLES = ("caregiver", "verifier")
ADULT_HELPER_ROLES = ("caregiver", "verifier")
HOWS = {"self": "they said yes", "parent": "a parent agreed", "poa": "agreed under power of attorney",
        "legacy": "the old 'Let my circle check my exposure' switch"}
WHAT = {"scan": "ran an exposure check on you",
        "results": "looked at your exposure results",
        "brokers": "opened the people-search sites list for you",
        "photos": "opened the photo check (reverse image search) for you"}
WHAT_MINE = {"scan": "You ran an exposure check on {who}",
             "results": "You looked at {who}'s exposure results",
             "brokers": "You opened the people-search sites list for {who}",
             "photos": "You opened the photo check for {who}"}
CONSENT_NEEDED = ("{who} hasn't said yes to exposure checks from you. Only they can choose who may check them, from "
                  "their own phone (Protect → My exposure → \"Let my circle check my exposure\" / Who may check me).")
NOT_IN_CIRCLE = "That person isn't in your family circle. Pick them from the list."
ADULT_ONLY = ("Only {who} can agree to this, from their own phone. Nobody can agree for another adult — a parent only "
              "for a child, a caregiver only with power of attorney.")
CHILD_REQUESTER = "A child's phone can't check someone else's exposure."
LEGACY_NOTICE = ("Your 'Let my circle check my exposure' switch now means each verifier in your circle may check you, "
                 "and you are told every time. You can choose exactly who may check you — or switch it off — in "
                 "Guardian → My exposure → Who may check me.")
WHERE = "Guardian → My exposure → Who may check me"
PHOTO_LINKS = [
    {"id": "google_lens", "name": "Google Lens", "url": "https://lens.google.com/",
     "steps": ["Open Google Lens and tap the upload (image) button.", "Pick the photo from your own phone.",
               "Look for profiles or pages using the photo that aren't the real person's."]},
    {"id": "bing_visual", "name": "Bing Visual Search", "url": "https://www.bing.com/visualsearch",
     "steps": ["Open Bing Visual Search and choose 'upload an image'.", "Pick the photo from your own phone.",
               "Look through 'Pages that include this image' for accounts that aren't the real person's."]},
    {"id": "tineye", "name": "TinEye", "url": "https://tineye.com/",
     "steps": ["Open TinEye and tap Upload.", "Pick the photo from your own phone.",
               "Check each match: is it an account or page pretending to be them?"]},
]
PHOTO_STEPS = ["Use a photo the person shares publicly (a profile picture is the usual one copied by fake accounts).",
               "If you find an account pretending to be them, report it from that account's page: open its menu, "
               "choose Report, then 'Pretending to be someone'.",
               "Tell the real person's friends not to accept requests from the copy."]
PHOTO_NOTE = ("Guardian never uploads or keeps the photo. You pick it on your own phone and the search site sees it, "
              "not Guardian.")

_mounted: dict[str, Any] = {}


# ====================================================================== small helpers
def _now() -> int:
    return int(time.time())


def _q(store, sql: str, args: tuple = ()) -> list:
    try:
        return store.q(sql, args)
    except Exception:  # noqa: BLE001 - another module's table may not exist here
        return []


def _ready(store, deps: dict | None = None) -> None:
    """Tables (this module's and identity's, which may mount later) plus the one-time legacy migration."""
    if getattr(store, "_covered_ready", False):
        return
    from . import identity
    store.ensure(identity.SCHEMA)
    store.ensure(SCHEMA)
    migrate_legacy(store, deps)
    try:
        store._covered_ready = True
    except Exception:  # noqa: BLE001 - a store that refuses attributes simply re-checks next time
        pass


def migrate_legacy(store, deps: dict | None = None) -> int:
    """exposure_consent.circle_ok = 1 -> a consent for every verifier, and a one-time notice that it can be narrowed.
    The old row is set to 2 (= moved here) so it is never moved twice. -> how many members were moved."""
    n, deps = 0, deps or _mounted.get("deps") or {}
    for r in _q(store, "SELECT member, ts FROM exposure_consent WHERE circle_ok=1"):
        m = r["member"]
        hh = household_for(deps, m)
        if not store.q("SELECT 1 FROM covered_consent WHERE subject=? AND requester=? AND revoked_ts IS NULL", (m, WILDCARD)):
            store.x("INSERT INTO covered_consent(household,subject,requester,granted_by,how,ts) VALUES(?,?,?,?,?,?)",
                    (hh, m, WILDCARD, m, "legacy", int(r["ts"] or _now())))
        store.x("INSERT OR IGNORE INTO covered_notices(member,kind,created) VALUES(?,?,?)", (m, "legacy", _now()))
        store.x("UPDATE exposure_consent SET circle_ok=2 WHERE member=?", (m,))
        n += 1
    return n


def _role(deps: dict, device: str, household: str) -> str:
    from . import identity
    return identity._role(deps, device, household)


def _label(store, device: str | None) -> str:
    from . import identity
    return identity._label(store, device)


def _clock(ts: int) -> str:
    return time.strftime("%I:%M %p", time.localtime(ts)).lstrip("0").lower()


def _first_seen(store, device: str) -> int | None:
    r = _q(store, "SELECT first_seen FROM device_meta WHERE device=?", (device,))
    return int(r[0]["first_seen"]) if r and r[0]["first_seen"] else None


def _is_new(store, device: str, window: int, now: int) -> bool:
    fs = _first_seen(store, device)
    return fs is None or now - fs < window


async def _notify(deps: dict, device: str, category: str, msg: str, escalate: bool = False) -> None:
    fn = deps.get("notify")
    if not fn:
        return
    try:
        await call(fn, device, category, msg, escalate=escalate)
    except Exception:  # noqa: BLE001
        log.exception("covered notify failed")


def _ledger(deps: dict, member: str, action: str, target: str | None, status: str, presence: bool,
            detail: str | None = None) -> None:
    fn = deps.get("identity_ledger")
    try:
        if fn:
            fn(member=member, actor="human", action=action, target=target, status=status, presence=presence, detail=detail)
        else:
            from . import identity
            identity.record_action(deps["store"], household_for(deps, member), member, "human", action, target, status,
                                   presence, detail)
    except Exception:  # noqa: BLE001 - bookkeeping must never fail the action itself
        log.exception("covered ledger write failed")


def _presence(deps: dict, device: str, action: str, token: str | None) -> dict:
    """identity.check_presence: a phone with a fingerprint key must send a fresh token for `action`; a phone without
    one passes as "not_enrolled" (the Part 8 rule). Raises the standard 403 when a token is needed."""
    from . import identity
    strict = deps.get("covered_require_key", os.environ.get("COVERED_REQUIRE_KEY", "1") != "0")
    if strict and action == "covered_lookup" and not identity.enrolled(deps["store"], device):
        # Checking someone else is the direction that can be abused, so it always needs a fingerprint key (a phone
        # without one can't run it), unlike the Part 8 default that lets key-less phones through.
        raise HTTPException(403, detail={"message": "Set up the fingerprint check (Identity Shield) before checking a "
                                                    "family member's exposure.", "presence": "required",
                                         "action": action, "how": "fingerprint", "enrol": True})
    return identity.check_presence(deps, device, action, token)


# ====================================================================== the circle
def circle(store, deps: dict, household: str) -> list[dict]:
    """Everyone in the household's circle: [{member, label, role}]. The only place a subject can come from."""
    from . import identity
    _ready(store, deps)
    return [{"member": p["member"], "label": p["label"], "role": p["role"]}
            for p in identity.people(store, deps, household)]


def resolve(store, deps: dict, caller: str, member: Any) -> str:
    """A circle member id from the caller's own household, exactly as listed. Anything else is a 404."""
    m = str(member or "").strip()
    if not m or m == caller:
        return caller
    household = household_for(deps, caller)
    if household_for(deps, m) != household or m not in {p["member"] for p in circle(store, deps, household)}:
        raise HTTPException(404, NOT_IN_CIRCLE)
    return m


def is_minor(store, member: str) -> bool:
    return bool(_q(store, "SELECT 1 FROM covered_minor WHERE member=?", (member,)))


def has_poa(store, elder: str, caregiver: str) -> bool:
    return bool(_q(store, "SELECT 1 FROM covered_poa WHERE elder=? AND caregiver=?", (elder, caregiver)))


def authority(store, deps: dict, caller: str, subject: str) -> str | None:
    """Who may agree for `subject`: 'self'; 'parent' (an adult owner, subject marked as a child); 'poa' (a caregiver
    or verifier the subject gave power of attorney to); otherwise None."""
    if caller == subject:
        return "self"
    household = household_for(deps, caller)
    role = _role(deps, caller, household)
    if is_minor(store, caller):
        return None
    if is_minor(store, subject) and role == "owner":
        return "parent"
    if has_poa(store, subject, caller) and role in POA_ROLES and not is_minor(store, subject):
        return "poa"
    return None


def _row_valid(store, deps: dict, r, requester: str | None, household: str) -> bool:
    if r["requester"] == WILDCARD and requester is not None and _role(deps, requester, household) != "verifier":
        return False
    if r["how"] == "parent" and not is_minor(store, r["subject"]):
        return False
    if r["how"] == "poa" and not has_poa(store, r["subject"], r["granted_by"]):
        return False
    return True


def consent_row(store, deps: dict, subject: str, requester: str):
    """The active consent letting `requester` check `subject`, or None."""
    _ready(store, deps)
    household = household_for(deps, subject)
    rows = store.q("SELECT * FROM covered_consent WHERE subject=? AND requester IN (?,?) AND revoked_ts IS NULL "
                   "ORDER BY (requester=?) DESC, id", (subject, requester, WILDCARD, WILDCARD))
    for r in rows:
        if _row_valid(store, deps, r, requester, household):
            return r
    return None


def has_consent(store, deps: dict, subject: str) -> bool:
    """Any active consent for this member (the overview's `circle_ok`)."""
    _ready(store, deps)
    household = household_for(deps, subject)
    return any(_row_valid(store, deps, r, None, household)
               for r in store.q("SELECT * FROM covered_consent WHERE subject=? AND revoked_ts IS NULL", (subject,)))


def _public_consent(store, deps: dict, r) -> dict:
    wild = r["requester"] == WILDCARD
    return {"id": r["id"], "requester": "verifiers" if wild else r["requester"],
            "label": "Every verifier in the circle" if wild else _label(store, r["requester"]),
            "how": r["how"], "how_words": HOWS.get(r["how"], r["how"]), "granted_by": r["granted_by"],
            "granted_by_label": _label(store, r["granted_by"]), "since": r["ts"]}


def consents_of(store, deps: dict, subject: str) -> list[dict]:
    household = household_for(deps, subject)
    return [_public_consent(store, deps, r) for r in
            store.q("SELECT * FROM covered_consent WHERE subject=? AND revoked_ts IS NULL ORDER BY id", (subject,))
            if _row_valid(store, deps, r, None, household)]


# ====================================================================== the legacy-switch notice
async def flush_notices(deps: dict) -> int:
    """Send the one-time 'you can narrow it' notices queued by the legacy migration."""
    store = deps["store"]
    _ready(store, deps)
    n = 0
    for r in store.q("SELECT member, kind FROM covered_notices WHERE sent_ts IS NULL"):
        store.x("UPDATE covered_notices SET sent_ts=? WHERE member=? AND kind=?", (_now(), r["member"], r["kind"]))
        await _notify(deps, r["member"], "covered_consent", LEGACY_NOTICE)
        n += 1
    return n


def purge(store) -> None:
    now = _now()
    store.x("DELETE FROM covered_lookups WHERE ts<?", (now - LOOKUP_KEEP_S,))
    store.x("DELETE FROM covered_alarms WHERE ts<?", (now - ALARM_KEEP_S,))
    store.x("DELETE FROM covered_consent WHERE revoked_ts IS NOT NULL AND revoked_ts<?", (now - LOOKUP_KEEP_S,))


# ====================================================================== consent
async def set_consent(deps: dict, caller: str, subject: Any, requester: Any, allow: bool, token: str | None) -> dict:
    """Grant (presence "covered_consent") or revoke (no fingerprint needed) one requester's consent."""
    store = deps["store"]
    _ready(store, deps)
    await flush_notices(deps)
    household = household_for(deps, caller)
    subj = resolve(store, deps, caller, subject)
    req_raw = str(requester or "").strip()
    if req_raw in ("verifiers", WILDCARD):
        req = WILDCARD
    elif req_raw == "all":
        if allow:
            raise HTTPException(400, "Pick one person (or 'verifiers') to say yes to.")
        req = "all"
    elif not req_raw:
        raise HTTPException(400, "Who may check? Pick the person from the list.")
    else:
        req = resolve(store, deps, caller, req_raw)
    if req == subj:
        raise HTTPException(400, "Everyone can always check their own exposure — there's nothing to agree to.")
    how = authority(store, deps, caller, subj)
    who = _label(store, subj)
    now = _now()
    if allow:
        if how is None:
            raise HTTPException(403, ADULT_ONLY.format(who=who))
        if req != WILDCARD and is_minor(store, req):
            raise HTTPException(400, CHILD_REQUESTER)
        pres = _presence(deps, caller, "covered_consent", token)
        verified = pres.get("presence") == "verified"
        same = store.q("SELECT id FROM covered_consent WHERE subject=? AND requester=? AND revoked_ts IS NULL", (subj, req))
        req_label = "every verifier in the circle" if req == WILDCARD else _label(store, req)
        if not same:
            store.x("INSERT INTO covered_consent(household,subject,requester,granted_by,how,ts) VALUES(?,?,?,?,?,?)",
                    (household, subj, req, caller, how, now))
            _ledger(deps, subj, "covered_consent", f"{req_label} may check exposure", "granted", verified and caller == subj,
                    HOWS[how])
            if caller != subj:
                _ledger(deps, caller, "covered_consent", f"for {who}: {req_label} may check exposure", "granted", verified,
                        HOWS[how])
                agent = "they" if req == caller else req_label
                await _notify(deps, subj, "covered_consent",
                              f"{_label(store, caller)} agreed that {agent} may check your exposure ({HOWS[how]}). You "
                              f"are told about every check, and you can change this any time in {WHERE}.")
            if req not in (WILDCARD, caller):
                await _notify(deps, req, "covered_consent",
                              f"You may now run exposure checks for {who} in Guardian. {who} is told each time.")
        whose = "your" if caller == subj else f"{who}'s"
        msg = (f"Done. {req_label[:1].upper() + req_label[1:]} may check {whose} exposure. Every check is reported, and "
               "it can be switched off any time.")
        return {"ok": True, "subject": subj, "requester": "verifiers" if req == WILDCARD else req, "allow": True, "how": how,
                "presence": pres.get("presence"), "message": msg, "consents": consents_of(store, deps, subj)}
    # revoke: the subject always may; a parent or POA holder for the member they speak for
    if how is None:
        raise HTTPException(403, ADULT_ONLY.format(who=who))
    if req == "all":
        rows = store.q("SELECT id, requester FROM covered_consent WHERE subject=? AND revoked_ts IS NULL", (subj,))
    else:
        rows = store.q("SELECT id, requester FROM covered_consent WHERE subject=? AND requester=? AND revoked_ts IS NULL",
                       (subj, req))
    for r in rows:
        store.x("UPDATE covered_consent SET revoked_ts=?, revoked_by=? WHERE id=?", (now, caller, r["id"]))
    if rows:
        target = "everyone" if req == "all" else ("every verifier" if req == WILDCARD else _label(store, req))
        _ledger(deps, subj, "covered_consent", f"{target} may no longer check exposure", "revoked", False)
        if caller != subj:
            _ledger(deps, caller, "covered_consent", f"for {who}: {target} may no longer check exposure", "revoked", False)
            await _notify(deps, subj, "covered_consent",
                          f"{_label(store, caller)} switched off exposure checks on you by {target}.")
    return {"ok": True, "subject": subj, "requester": "verifiers" if req == WILDCARD else req, "allow": False, "how": how,
            "revoked": len(rows), "message": "Switched off. Nobody you removed can check your exposure now."
            if caller == subj else f"Switched off for {who}.", "consents": consents_of(store, deps, subj)}


async def legacy_switch(deps: dict, member: str, on: bool, token: str | None) -> dict:
    """exposure.py's old POST /api/f/exposure/consent {circle_ok}: on = every verifier, off = nobody."""
    if on:
        await set_consent(deps, member, member, WILDCARD, True, token)
    else:
        await set_consent(deps, member, member, "all", False, token)
    return {"ok": True, "circle_ok": has_consent(deps["store"], deps, member)}


# ====================================================================== children + power of attorney
async def set_minor(deps: dict, caller: str, member: Any, minor: bool, pres: dict) -> dict:
    store = deps["store"]
    _ready(store, deps)
    household = household_for(deps, caller)
    target = resolve(store, deps, caller, member)
    if target == caller:
        if minor or not is_minor(store, caller):
            raise HTTPException(400, "Pick the child from the list.")
        # a member marked as a child may clear it themselves (they already control every consent about them)
    else:
        if _role(deps, caller, household) != "owner" or is_minor(store, caller):
            raise HTTPException(403, "Only a parent (an owner in the circle) can mark a child's phone.")
        if _role(deps, target, household) in ADULT_HELPER_ROLES:
            raise HTTPException(400, "A verifier or caregiver is an adult in Guardian, so they can't be marked as a child.")
    who = _label(store, target)
    verified = pres.get("presence") == "verified"
    if minor:
        store.x("INSERT OR REPLACE INTO covered_minor(member,household,set_by,ts) VALUES(?,?,?,?)",
                (target, household, caller, _now()))
        _ledger(deps, target, "covered_consent", f"marked as a child by {_label(store, caller)}", "changed", False)
        _ledger(deps, caller, "covered_consent", f"marked {who} as a child", "changed", verified)
        await _notify(deps, target, "covered_consent",
                      f"{_label(store, caller)} marked you as a child in Guardian. This lets a parent agree to exposure "
                      f"checks for you. You are told about every check. If this is wrong, you can clear it in {WHERE}.")
        msg = f"{who} is marked as a child. A parent can now agree to exposure checks for them."
    else:
        had = is_minor(store, target)
        store.x("DELETE FROM covered_minor WHERE member=?", (target,))
        n = 0
        for r in store.q("SELECT id FROM covered_consent WHERE subject=? AND how='parent' AND revoked_ts IS NULL", (target,)):
            store.x("UPDATE covered_consent SET revoked_ts=?, revoked_by=? WHERE id=?", (_now(), caller, r["id"]))
            n += 1
        if had:
            _ledger(deps, target, "covered_consent", "no longer marked as a child", "changed", verified and target == caller,
                    f"{n} parent consent(s) ended")
            if caller != target:
                _ledger(deps, caller, "covered_consent", f"{who} no longer marked as a child", "changed", verified)
                await _notify(deps, target, "covered_consent",
                              f"{_label(store, caller)} cleared the 'child' mark on your phone. Only you can agree to "
                              "exposure checks on you now.")
        msg = f"{who} is no longer marked as a child. Only they can agree to exposure checks now."
    return {"ok": True, "member": target, "minor": bool(minor), "presence": pres.get("presence"), "message": msg}


async def set_poa(deps: dict, caller: str, body: dict, pres: dict) -> dict:
    store = deps["store"]
    _ready(store, deps)
    household = household_for(deps, caller)
    on = bool(body.get("on"))
    verified = pres.get("presence") == "verified"
    if body.get("elder") not in (None, ""):                  # the caregiver gives it up from their own phone
        if on:
            raise HTTPException(400, "Power of attorney is given by the member themselves, from their own phone.")
        elder = resolve(store, deps, caller, body.get("elder"))
        if elder == caller or not has_poa(store, elder, caller):
            raise HTTPException(404, "You don't hold power of attorney for that person in Guardian.")
        caregiver = caller
    else:
        elder = caller
        caregiver = resolve(store, deps, caller, body.get("caregiver"))
        if caregiver == caller:
            raise HTTPException(400, "Pick the caregiver from the list.")
    if on:
        if is_minor(store, elder):
            raise HTTPException(400, "A child's phone can't give power of attorney. A parent agrees for a child.")
        if _role(deps, caregiver, household) not in POA_ROLES or is_minor(store, caregiver):
            raise HTTPException(400, "Power of attorney can go to a caregiver or a verifier in your circle.")
        store.x("INSERT OR REPLACE INTO covered_poa(elder,caregiver,household,ts) VALUES(?,?,?,?)",
                (elder, caregiver, household, _now()))
        _ledger(deps, elder, "covered_consent", f"power of attorney to {_label(store, caregiver)}", "granted", verified)
        _ledger(deps, caregiver, "covered_consent", f"power of attorney from {_label(store, elder)}", "granted", False)
        await _notify(deps, caregiver, "covered_consent",
                      f"{_label(store, elder)} gave you power of attorney in Guardian: you may agree to exposure checks for "
                      "them. They are told about every check.")
        msg = f"{_label(store, caregiver)} may now agree to exposure checks for you. You can take this back any time."
    else:
        store.x("DELETE FROM covered_poa WHERE elder=? AND caregiver=?", (elder, caregiver))
        for r in store.q("SELECT id FROM covered_consent WHERE subject=? AND how='poa' AND granted_by=? AND revoked_ts IS NULL",
                         (elder, caregiver)):
            store.x("UPDATE covered_consent SET revoked_ts=?, revoked_by=? WHERE id=?", (_now(), caller, r["id"]))
        _ledger(deps, elder, "covered_consent", f"power of attorney to {_label(store, caregiver)} ended", "revoked",
                verified and caller == elder)
        _ledger(deps, caregiver, "covered_consent", f"power of attorney from {_label(store, elder)} ended", "revoked",
                verified and caller == caregiver)
        other = caregiver if caller == elder else elder
        await _notify(deps, other, "covered_consent",
                      f"Power of attorney in Guardian between {_label(store, elder)} and {_label(store, caregiver)} has ended. "
                      "Any exposure checks agreed under it are off.")
        msg = "Power of attorney ended. Anything agreed under it is switched off."
    return {"ok": True, "elder": elder, "caregiver": caregiver, "on": on, "presence": pres.get("presence"), "message": msg}


# ====================================================================== the lookup gate
def permitted(deps: dict, requester: str, member: Any) -> str:
    """Household + consent only (no presence, no count): for polling a check that was already allowed."""
    store = deps["store"]
    _ready(store, deps)
    subject = resolve(store, deps, requester, member)
    if subject == requester:
        return requester
    if is_minor(store, requester):
        raise HTTPException(403, CHILD_REQUESTER)
    if consent_row(store, deps, subject, requester) is None:
        raise HTTPException(403, CONSENT_NEEDED.format(who=_label(store, subject)))
    return subject


def _session(store, requester: str, subject: str, now: int) -> int | None:
    r = store.q("SELECT session FROM covered_lookups WHERE requester=? AND subject=? ORDER BY ts DESC, id DESC LIMIT 1",
                (requester, subject))
    if not r or r[0]["session"] is None:
        return None
    start = store.q("SELECT ts FROM covered_lookups WHERE id=?", (r[0]["session"],))
    return int(r[0]["session"]) if start and now - int(start[0]["ts"]) < SESSION_S else None


def _sessions(store, now: int, subject: str, requester: str | None = None) -> int:
    if requester is None:
        r = store.q("SELECT COUNT(DISTINCT session) n FROM covered_lookups WHERE subject=? AND ts>=?", (subject, now - DAY))
    else:
        r = store.q("SELECT COUNT(DISTINCT session) n FROM covered_lookups WHERE requester=? AND subject=? AND ts>=?",
                    (requester, subject, now - DAY))
    return int(r[0]["n"] or 0)


def _owners(store, deps: dict, household: str) -> list[str]:
    return [p["member"] for p in circle(store, deps, household) if p["role"] == "owner" and not is_minor(store, p["member"])]


async def _alarm(deps: dict, household: str, kind: str, subject: str, requester: str, to_subject: str, to_family: str) -> bool:
    store, now = deps["store"], _now()
    if store.q("SELECT 1 FROM covered_alarms WHERE kind=? AND subject=? AND requester=? AND ts>=?",
               (kind, subject, requester, now - DAY)):
        return False
    store.x("INSERT INTO covered_alarms(household,kind,subject,requester,ts) VALUES(?,?,?,?,?)",
            (household, kind, subject, requester, now))
    _ledger(deps, subject, "covered_lookup", f"by {_label(store, requester)}", "alarm", False, kind)
    await _notify(deps, subject, "covered_alarm", to_subject + f" If this wasn't expected, open {WHERE}.", escalate=True)
    for o in _owners(store, deps, household):
        if o not in (subject, requester):
            await _notify(deps, o, "covered_alarm", to_family + " Please check in with them.", escalate=True)
    return True


async def allowed(deps: dict, requester: str, member: Any, what: str, token: str | None = None,
                  precheck: Callable[[str], Any] | None = None) -> str:
    """The gate for every lookup of another member. -> the subject's member id (the requester's own id when `member`
    is empty or themselves: no gate). Raises 404 (not in the circle), 403 (no consent / presence needed), 429 (limit).
    `precheck(subject)` runs after the consent check and before anything is counted (e.g. "nothing to scan")."""
    if what not in WHAT:
        raise ValueError(f"unknown lookup {what!r}")
    store = deps["store"]
    _ready(store, deps)
    await flush_notices(deps)
    subject = permitted(deps, requester, member)
    if subject == requester:
        return requester
    household = household_for(deps, requester)
    row = consent_row(store, deps, subject, requester)
    req_l, subj_l = _label(store, requester), _label(store, subject)
    if precheck is not None:
        await call(precheck, subject)
    now = _now()
    session = _session(store, requester, subject, now)
    if session is None and _sessions(store, now, subject, requester) >= LOOKUPS_PER_DAY:
        await _alarm(deps, household, "blocked", subject, requester,
                     f"{req_l} tried to check your exposure again today, after {LOOKUPS_PER_DAY} checks. Guardian stopped it.",
                     f"{req_l} tried to check {subj_l}'s exposure again today, after {LOOKUPS_PER_DAY} checks. Guardian stopped it.")
        raise HTTPException(429, f"You've checked {subj_l} {LOOKUPS_PER_DAY} times today. Guardian allows {LOOKUPS_PER_DAY} "
                                 "checks a day so nobody is watched too closely. Try again tomorrow.",
                            headers={"Retry-After": "3600"})
    pres = _presence(deps, requester, "covered_lookup", token)
    verified = pres.get("presence") == "verified"
    notified_before = session is not None and bool(
        store.q("SELECT 1 FROM covered_lookups WHERE session=? AND what=?", (session, what)))
    lid = store.x("INSERT INTO covered_lookups(household,requester,subject,what,ts,session,presence) VALUES(?,?,?,?,?,?,?)",
                  (household, requester, subject, what, now, session, int(verified)))
    if session is None:
        store.x("UPDATE covered_lookups SET session=? WHERE id=?", (lid, lid))
    _ledger(deps, subject, "covered_lookup", f"by {req_l}", "done", False, WHAT[what])
    _ledger(deps, requester, "covered_lookup", subj_l, "done", verified, WHAT_MINE[what].format(who=subj_l))
    if not notified_before:
        await _notify(deps, subject, "covered_lookup",
                      f"{req_l} {WHAT[what]}, {_clock(now)}. Not expected? Change who may check you in {WHERE}.")
    # ---- abuse alarms (each at most once a day per pair and kind)
    if session is None:
        if _sessions(store, now, subject, requester) >= LOOKUPS_PER_DAY:
            await _alarm(deps, household, "repeat", subject, requester,
                         f"{req_l} has checked your exposure {LOOKUPS_PER_DAY} times today.",
                         f"{req_l} has checked {subj_l}'s exposure {LOOKUPS_PER_DAY} times today.")
        if _sessions(store, now, subject) >= SUBJECT_BUSY:
            await _alarm(deps, household, "busy", subject, WILDCARD,
                         f"Your exposure has been checked {SUBJECT_BUSY} times today by your circle.",
                         f"{subj_l}'s exposure has been checked {SUBJECT_BUSY} times today.")
    new_subject = _is_new(store, subject, NEW_MEMBER_S, now)
    new_requester = _is_new(store, requester, NEW_MEMBER_S, now)
    if new_subject or new_requester:
        joined = subj_l if new_subject else req_l
        await _alarm(deps, household, "new_member", subject, requester,
                     f"{req_l} checked your exposure on the same day {'you were' if new_subject else joined + ' was'} added "
                     "to the family circle.",
                     f"{req_l} checked {subj_l}'s exposure on the same day {joined} was added to the family circle.")
    if row is not None and now - int(row["ts"]) <= QUICK_USE_S and (
            _is_new(store, requester, NEW_DEVICE_S, now) or _is_new(store, row["granted_by"], NEW_DEVICE_S, now)):
        await _alarm(deps, household, "quick_consent", subject, requester,
                     f"{req_l} used the exposure-check permission minutes after it was given, from a new phone.",
                     f"{req_l} used permission to check {subj_l}'s exposure minutes after it was given, from a new phone.")
    return subject


# ====================================================================== views
def people_view(store, deps: dict, caller: str) -> dict:
    household = household_for(deps, caller)
    everyone = circle(store, deps, household)
    me = next((p for p in everyone if p["member"] == caller), {"member": caller, "label": _label(store, caller),
                                                               "role": _role(deps, caller, household)})
    out = []
    for p in everyone:
        m = p["member"]
        if m == caller:
            continue
        auth = authority(store, deps, caller, m)
        out.append({"member": m, "label": p["label"], "role": p["role"], "minor": is_minor(store, m),
                    "i_may_check": consent_row(store, deps, m, caller) is not None and not is_minor(store, caller),
                    "they_may_check_me": consent_row(store, deps, caller, m) is not None and not is_minor(store, m),
                    "i_can_agree_for": auth if auth in ("parent", "poa") else None,
                    "poa_to_them": has_poa(store, caller, m), "poa_from_them": has_poa(store, m, caller)})
    return {"me": {"member": caller, "label": me["label"], "role": me["role"], "minor": is_minor(store, caller)},
            "people": out, "limits": {"lookups_per_day": LOOKUPS_PER_DAY, "session_minutes": SESSION_S // 60}}


def consent_view(store, deps: dict, caller: str) -> dict:
    household = household_for(deps, caller)
    others = []
    for p in circle(store, deps, household):
        if p["member"] == caller:
            continue
        auth = authority(store, deps, caller, p["member"])
        if auth in ("parent", "poa"):
            others.append({"member": p["member"], "label": p["label"], "how": auth,
                           "consents": consents_of(store, deps, p["member"])})
    legacy = store.q("SELECT 1 FROM covered_consent WHERE subject=? AND how='legacy' AND revoked_ts IS NULL", (caller,))
    return {"member": caller, "consents": consents_of(store, deps, caller), "minor": is_minor(store, caller),
            "poa": [{"caregiver": r["caregiver"], "label": _label(store, r["caregiver"]), "since": r["ts"]}
                    for r in store.q("SELECT caregiver, ts FROM covered_poa WHERE elder=? ORDER BY ts", (caller,))],
            "poa_for": [{"elder": r["elder"], "label": _label(store, r["elder"]), "since": r["ts"]}
                        for r in store.q("SELECT elder, ts FROM covered_poa WHERE caregiver=? ORDER BY ts", (caller,))],
            "for_others": others, "notice": LEGACY_NOTICE if legacy else None}


def lookups_view(store, deps: dict, caller: str, days: int = 90) -> dict:
    since = _now() - max(1, min(int(days or 90), 400)) * DAY
    mine = [{"id": r["id"], "ts": r["ts"], "what": r["what"], "member": r["subject"], "label": _label(store, r["subject"]),
             "text": WHAT_MINE[r["what"]].format(who=_label(store, r["subject"])), "presence": bool(r["presence"])}
            for r in store.q("SELECT * FROM covered_lookups WHERE requester=? AND ts>=? ORDER BY ts DESC, id DESC LIMIT 200",
                             (caller, since)) if r["what"] in WHAT]
    of_me = [{"id": r["id"], "ts": r["ts"], "what": r["what"], "member": r["requester"], "label": _label(store, r["requester"]),
              "text": f"{_label(store, r['requester'])} {WHAT[r['what']]}", "presence": bool(r["presence"])}
             for r in store.q("SELECT * FROM covered_lookups WHERE subject=? AND ts>=? ORDER BY ts DESC, id DESC LIMIT 200",
                              (caller, since)) if r["what"] in WHAT]
    return {"mine": mine, "of_me": of_me, "days": days}


def photos_view(store, member: str, own: bool) -> dict:
    return {"member": member, "own": own, "links": [dict(x) for x in PHOTO_LINKS], "steps": list(PHOTO_STEPS),
            "note": PHOTO_NOTE}


# ====================================================================== family summary (counts only)
def summary(store, household: str) -> dict:
    _ready(store)
    since = _now() - 7 * DAY
    one = lambda sql, args: int((_q(store, sql, args) or [{"n": 0}])[0]["n"] or 0)  # noqa: E731
    return {"consents": one("SELECT COUNT(*) n FROM covered_consent WHERE household=? AND revoked_ts IS NULL", (household,)),
            "covered_people": one("SELECT COUNT(DISTINCT subject) n FROM covered_consent WHERE household=? AND revoked_ts IS NULL",
                                  (household,)),
            "minors": one("SELECT COUNT(*) n FROM covered_minor WHERE household=?", (household,)),
            "poa": one("SELECT COUNT(*) n FROM covered_poa WHERE household=?", (household,)),
            "lookups_7d": one("SELECT COUNT(DISTINCT session) n FROM covered_lookups WHERE household=? AND ts>=?", (household, since)),
            "alarms_7d": one("SELECT COUNT(*) n FROM covered_alarms WHERE household=? AND ts>=?", (household, since))}


# ====================================================================== routes
class CoveredWorker:
    """Sends the legacy-switch notices once the app is running, and purges old lookup rows."""

    def __init__(self, deps: dict):
        self.deps = deps
        self._task: asyncio.Task | None = None

    async def _run(self):
        try:
            purge(self.deps["store"])
            await flush_notices(self.deps)
        except Exception:  # noqa: BLE001
            log.exception("covered start-up work failed")

    def start(self):
        try:
            self._task = asyncio.get_running_loop().create_task(self._run())
        except RuntimeError:
            self._task = None

    async def stop(self):
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass


def mount(r, deps: dict) -> CoveredWorker:
    store, device_auth = deps["store"], deps["device_auth"]
    _mounted["deps"] = deps
    _ready(store, deps)
    migrate_legacy(store, deps)                  # also when another module touched this store first
    no_store = {"Cache-Control": "no-store"}
    make_presence = deps.get("require_presence")
    if make_presence is None:
        from . import identity
        make_presence = lambda action: identity.require_presence(deps, action)  # noqa: E731
    consent_presence = make_presence("covered_consent")

    @r.get("/api/f/covered/people")
    async def covered_people(device: str = Depends(device_auth)):
        await flush_notices(deps)
        return JSONResponse(people_view(store, deps, device), headers=no_store)

    @r.get("/api/f/covered/consent")
    async def covered_consent_get(device: str = Depends(device_auth)):
        await flush_notices(deps)
        return JSONResponse(consent_view(store, deps, device), headers=no_store)

    @r.post("/api/f/covered/consent")
    async def covered_consent_set(body: dict = Body(...), device: str = Depends(device_auth),
                                  x_guardian_presence: str | None = Header(default=None)):
        body = body or {}
        if "allow" not in body:
            raise HTTPException(400, "Send allow: true to say yes, or allow: false to switch it off.")
        store.touch_device(device)
        return await set_consent(deps, device, body.get("subject"), body.get("requester"), bool(body.get("allow")),
                                 x_guardian_presence)

    @r.post("/api/f/covered/minor")
    async def covered_minor(body: dict = Body(...), device: str = Depends(device_auth),
                            pres: dict = Depends(consent_presence)):
        body = body or {}
        if "minor" not in body:
            raise HTTPException(400, "Send minor: true or false.")
        return await set_minor(deps, device, body.get("member"), bool(body.get("minor")), pres)

    @r.post("/api/f/covered/poa")
    async def covered_poa(body: dict = Body(...), device: str = Depends(device_auth),
                          pres: dict = Depends(consent_presence)):
        body = body or {}
        if "on" not in body:
            raise HTTPException(400, "Send on: true or false.")
        return await set_poa(deps, device, body, pres)

    @r.get("/api/f/covered/lookups")
    async def covered_lookups(days: int = 90, device: str = Depends(device_auth)):
        return JSONResponse(lookups_view(store, deps, device, days), headers=no_store)

    @r.get("/api/f/covered/photos")
    async def covered_photos(member: str | None = None, device: str = Depends(device_auth),
                             x_guardian_presence: str | None = Header(default=None)):
        store.touch_device(device)
        subject = await allowed(deps, device, member, "photos", x_guardian_presence)
        return JSONResponse(photos_view(store, subject, subject == device), headers=no_store)

    return CoveredWorker(deps)
