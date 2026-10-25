"""Identity Shield (Part 8, module A): "is it really you?", "is it really them?", the official numbers, a
minimum-data identity vault, one Identity Shield score, and a ledger of everything Guardian did for the member.

  * Step-up ("is it really you?")   Each phone enrols one hardware-backed key: an Android Keystore EC P-256 key
                                    that needs the fingerprint (or the phone's PIN) for every use. The phone
                                    sends the public key once (X.509 SubjectPublicKeyInfo, DER, base64). For a
                                    sensitive action the phone asks for a challenge, signs the exact UTF-8 string
                                    `message` = "<nonce>|<action>|<device>" with SHA256withECDSA after the
                                    BiometricPrompt, and trades the signature for a presence token: single use,
                                    2 minutes, bound to that action and that phone. Other modules attach
                                    `require_presence(deps, action)`; the token travels in the
                                    `X-Guardian-Presence` header. A phone that has not enrolled a key yet keeps
                                    working exactly as before (the reply says `presence: "not_enrolled"`).
                                    The web app has no keystore: once the household turns "Confirm admin
                                    changes" on, the admin gets a token by typing the Security Center password
                                    again, or by approving on an enrolled phone ("Approve on your phone").
                                    An attestation chain, when sent, is checked for consistency (the leaf
                                    carries the enrolled key; each certificate is signed by the next). The
                                    Google root is not pinned here, so the result is recorded as
                                    "chain_ok", never as "hardware proven".
  * Verify a contact                From the protected person's phone: "is this really my grandson?" Guardian
                                    asks the claimed person's own phone "Are you contacting Mom right now by
                                    phone call?" (Yes / No / Not me). Only people who switched on "Let my family
                                    check it's really me" can be asked (on by default for verifiers). No answer
                                    in 3 minutes -> "Couldn't confirm — call them back on the number you already
                                    have" plus the safe-word check. A "No" or "Not me" is an impersonation
                                    attempt: it goes to the family through the assurance court (hard evidence:
                                    the claimed person said so on their own phone).
  * Official contact directory      data/official_contacts.json: official numbers and fraud pages read from each
                                    organisation's own site on the build date (source URL per number). Used by
                                    the callback flow ("hang up and call X at <official number>") and handed to
                                    the guardian model as trusted facts (`trusted_facts()`).
  * Identity vault (minimum data)   Masked values and keyed (salted) hashes only — never a full number. SSN: last
                                    4 + a hash of the full number for leak matching; licence: state + last 4 +
                                    expiry; passport: country + expiry; Medicare: last 4; bank/card: issuer +
                                    last 4; phone and email: masked + hash. The hash key (the salt) lives in
                                    <DATA_DIR>/identity_vault.key (0600) and never leaves the home PC.
                                    Reminders: document expiry, the IRS IP PIN every January, credit freezes per
                                    bureau with the exact freeze / thaw pages, the carrier port-out PIN, and a
                                    "freeze age" nudge once a year.
  * Identity Shield score           0-100 from step-up, verify-contact, freezes, the vault, port-out PIN, IP PIN,
                                    My exposure findings and email aliases in use. Feeds the assurance
                                    `identity` layer (elder / adult) and the family page (counts only).
  * Action ledger                   identity_actions: every sensitive action and everything Guardian did for the
                                    member (actor human | ai), with whether a presence check was passed.
                                    `record_action(...)` is the hook for other modules (the advisor's actions).

Routes (bearer device token unless noted; "either" = a linked phone or the admin session):
    POST   /api/f/identity/keys                 {public_key_spki_b64, attestation_chain?: [b64 DER], label?}
    GET    /api/f/identity/keys
    DELETE /api/f/identity/keys/{key_id}        (phone: presence "identity_key"; admin: web presence when on)
    POST   /api/f/identity/challenge            {action}
    POST   /api/f/identity/verify               {challenge_id, signature_b64}
    GET    /api/f/identity/actions              (either) the actions a presence token can be bound to
    GET    /api/f/identity/settings             own settings
    POST   /api/f/identity/settings             {let_family_check?, purchase_fingerprint?}   presence "identity_settings"
    GET    /api/f/identity/approvals            web approvals waiting for this phone
    POST   /api/f/identity/approvals/{id}/deny
    GET    /api/f/identity/web                  (admin) {stepup, enrolled_phones}
    POST   /api/f/identity/web                  (admin) {stepup}            turning it off needs presence "web_stepup"
    POST   /api/f/identity/presence/password    (admin) {action, password}  -> presence token for the admin
    POST   /api/f/identity/presence/request     (admin) {action, member?}   -> push "Approve on your phone"
    GET    /api/f/identity/presence/request/{id} (admin) poll; the token is handed over once
    GET    /api/f/identity/verify-contact/people    who can be checked
    POST   /api/f/identity/verify-contact       {claimed, channel: call|text|email|in_person, note?}
    GET    /api/f/identity/verify-contact/inbox     questions waiting for this phone (the claimed person)
    GET    /api/f/identity/verify-contact/{id}      the asker polls
    POST   /api/f/identity/verify-contact/{id}/answer {answer: yes|no|not_me}   the claimed person only
    GET    /api/f/identity/official?q=          (either) official numbers / fraud pages
    GET    /api/f/identity/vault                own vault, reminders, freezes, checklist
    POST   /api/f/identity/vault                {kind, value?|last4?, state?, country?, issuer?, expires?, notes?, id?}
                                                presence "vault_edit"
    DELETE /api/f/identity/vault/{item_id}      presence "vault_edit"
    POST   /api/f/identity/freezes              {bureau, status: frozen|thawed|unknown|not_needed}
    POST   /api/f/identity/checklist            {item: ip_pin|port_out_pin, done}
    GET    /api/f/identity/summary              own Identity Shield score
    GET    /api/f/identity/ledger?days=&member= (either; a phone sees its own)
"""
from __future__ import annotations

import base64
import calendar
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
import uuid
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from fastapi import Body, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from .common import _DENIED, call, device_or_admin, household_for, soft

log = logging.getLogger("guardian.features.identity")

SCHEMA = """
CREATE TABLE IF NOT EXISTS identity_keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT, member TEXT NOT NULL, household TEXT NOT NULL, public_key TEXT NOT NULL,
    key_hash TEXT NOT NULL, label TEXT, attestation TEXT NOT NULL DEFAULT 'none', created INTEGER NOT NULL,
    last_used INTEGER, revoked INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS identity_keys_member ON identity_keys(member, revoked);
CREATE TABLE IF NOT EXISTS identity_challenges (
    id TEXT PRIMARY KEY, member TEXT NOT NULL, household TEXT NOT NULL, action TEXT NOT NULL, nonce TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'device', web_id TEXT, created INTEGER NOT NULL, expires INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', marker TEXT);
CREATE TABLE IF NOT EXISTS identity_presence (
    token_hash TEXT PRIMARY KEY, member TEXT NOT NULL, household TEXT NOT NULL, action TEXT NOT NULL,
    method TEXT NOT NULL, created INTEGER NOT NULL, expires INTEGER NOT NULL, used_ts INTEGER, marker TEXT);
CREATE TABLE IF NOT EXISTS identity_web_requests (
    id TEXT PRIMARY KEY, household TEXT NOT NULL, action TEXT NOT NULL, created INTEGER NOT NULL,
    expires INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending', decided_by TEXT, issued INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS identity_household (
    household TEXT PRIMARY KEY, web_stepup INTEGER NOT NULL DEFAULT 0, updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS identity_settings (
    member TEXT PRIMARY KEY, household TEXT NOT NULL, let_family_check INTEGER, purchase_fingerprint INTEGER NOT NULL DEFAULT 0,
    updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS identity_verifications (
    id TEXT PRIMARY KEY, household TEXT NOT NULL, asker TEXT NOT NULL, claimed TEXT NOT NULL, channel TEXT NOT NULL,
    note TEXT, created INTEGER NOT NULL, expires INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'waiting',
    answer TEXT, answered_ts INTEGER, escalated INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS identity_verifications_claimed ON identity_verifications(claimed, status);
CREATE TABLE IF NOT EXISTS identity_vault (
    id INTEGER PRIMARY KEY AUTOINCREMENT, member TEXT NOT NULL, household TEXT NOT NULL, kind TEXT NOT NULL,
    masked_value TEXT NOT NULL, value_hash TEXT, issuer TEXT, expires TEXT, notes TEXT, created INTEGER NOT NULL,
    updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS identity_freezes (
    member TEXT NOT NULL, household TEXT NOT NULL, bureau TEXT NOT NULL, status TEXT NOT NULL, ts INTEGER NOT NULL,
    PRIMARY KEY (member, bureau));
CREATE TABLE IF NOT EXISTS identity_checklist (
    member TEXT NOT NULL, item TEXT NOT NULL, done_ts INTEGER NOT NULL, PRIMARY KEY (member, item));
CREATE TABLE IF NOT EXISTS identity_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, member TEXT NOT NULL, household TEXT NOT NULL, ts INTEGER NOT NULL,
    actor TEXT NOT NULL, action TEXT NOT NULL, target TEXT, status TEXT NOT NULL, presence INTEGER NOT NULL DEFAULT 0,
    detail TEXT);
CREATE INDEX IF NOT EXISTS identity_actions_member ON identity_actions(member, ts DESC);
CREATE TABLE IF NOT EXISTS identity_key_recovery (
    member TEXT PRIMARY KEY, household TEXT NOT NULL, public_key TEXT NOT NULL, chain_json TEXT, label TEXT,
    requested INTEGER NOT NULL, activates INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending');
"""

DAY = 86400
PRESENCE_HEADER = "X-Guardian-Presence"
PRESENCE_TTL_S = 120
CHALLENGE_TTL_S = 120
VERIFY_CONTACT_TTL_S = 180
CHALLENGES_PER_MIN = 10
PASSWORD_TRIES_PER_MIN = 5
VERIFY_PENDING_MAX = 3
VERIFY_PER_HOUR = 20
LEDGER_KEEP_DAYS = 400
VERIFY_KEEP_DAYS = 90
# Android throws a fingerprint key away when a new fingerprint is added, so the old key can't approve its own
# replacement. A phone may instead ask for a new key that switches on after this wait unless it is cancelled from
# the phone, or the admin removes the old key (then the phone enrols straight away).
RECOVERY_HOURS = max(1, int(os.environ.get("IDENTITY_RECOVERY_HOURS", "24") or 24))
ADMIN = "admin"                       # the member a web (admin session) presence token is bound to
VAULT_KEY_FILE = "identity_vault.key"
CONTACTS_FILE = Path(__file__).parent / "data" / "official_contacts.json"
ATTESTATION_OID = "1.3.6.1.4.1.11129.2.1.17"      # Android key attestation extension
ALIAS_TABLES = ("shield_aliases",)                 # Part 8 module B's email aliases (member, ..., status|enabled)

# The actions a presence token can be bound to, with the words the phone shows under the fingerprint prompt.
ACTIONS: dict[str, str] = {
    "vault_edit": "change your identity vault",
    "optout_profile": "change your opt-out details",
    "payee_change": "add or remove a known payee",
    "circle_role": "change someone's role in the family circle",
    "purchase_approve": "approve a purchase",
    "alias_create": "create an email alias",
    "alias_delete": "turn off or delete an email alias",
    "ai_action": "let Guardian do this for you",
    "identity_key": "change your fingerprint key",
    "identity_settings": "change your Identity Shield settings",
    "web_stepup": "change how Security Center confirms admin changes",
    "covered_consent": "change who may check your (or your family member's) exposure",
    "covered_lookup": "run an exposure check on a family member",
    "trail_choice": "choose where your alias email goes",
}
CHANNELS = {"call": "phone call", "text": "text message", "email": "email", "in_person": "in person"}
ANSWERS = ("yes", "no", "not_me")
FREEZE_STATUSES = ("frozen", "thawed", "unknown", "not_needed")
BUREAUS = {   # id -> (weight in the score, short name); pages and phones come from the official directory
    "equifax": (8, "Equifax"), "experian": (8, "Experian"), "transunion": (8, "TransUnion"),
    "innovis": (2, "Innovis"), "nctue": (2, "NCTUE"), "chexsystems": (2, "ChexSystems"),
}
VAULT_KINDS = {
    "ssn": "Social Security number", "drivers_license": "Driver's licence", "passport": "Passport",
    "medicare": "Medicare card", "bank": "Bank account", "card": "Credit or debit card",
    "phone": "Phone number", "email": "Email address",
}
CHECKLIST = {
    "ip_pin": "Get this year's IRS Identity Protection PIN",
    "port_out_pin": "Set a port-out (number transfer) PIN with your phone carrier",
}
IP_PIN_URL = "https://www.irs.gov/identity-theft-fraud-scams/get-an-identity-protection-pin"
DOT = "•••"
NOT_ENROLLED = "not_enrolled"
VERIFIED = "verified"

_registry: dict[int, dict] = {}       # id(app) -> deps, for the circle's admin route (mounted outside the feature layer)
_mounted: dict[str, Any] = {}
_pw_attempts: dict[str, deque] = defaultdict(deque)


# ====================================================================== small helpers
def _q(store, sql: str, args: tuple = ()) -> list:
    """A read that tolerates another module's table not being there."""
    try:
        return store.q(sql, args)
    except Exception:  # noqa: BLE001
        return []


def _dep(deps: dict, name: str, *args, default=None):
    fn = (deps or {}).get(name)
    if not fn:
        return default
    try:
        return fn(*args)
    except Exception:  # noqa: BLE001
        log.exception("%s failed", name)
        return default


def _now() -> int:
    return int(time.time())


def _label(store, device: str | None) -> str:
    if device in (None, ADMIN):
        return "Security Center"
    r = store.q("SELECT label FROM device_meta WHERE device=?", (device,))
    return (r[0]["label"] if r and r[0]["label"] else None) or "A family member"


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def device_tag(device: str) -> str:
    """The `device` part of the signed message: a short stable tag, not the device id itself."""
    return hashlib.sha256(b"guardian-presence:" + str(device).encode()).hexdigest()[:16]


def _scrub(text: Any, n: int = 120) -> str | None:
    """Free text that may be stored: no long digit runs (account numbers, SSNs), single line, bounded."""
    if text in (None, ""):
        return None
    t = re.sub(r"\d[\d\s-]{4,}\d", "•••", " ".join(str(text).split()))
    return t[:n] or None


def _b64(s: Any, limit: int = 16384) -> bytes:
    raw = str(s or "").strip()
    if not raw or len(raw) > limit:
        raise ValueError("empty or too long")
    raw = re.sub(r"\s+", "", raw).replace("-", "+").replace("_", "/")
    raw += "=" * (-len(raw) % 4)
    return base64.b64decode(raw, validate=True)


def _register(deps: dict) -> None:
    app = deps.get("app")
    if app is not None:
        _registry[id(app)] = deps


def _role(deps: dict, device: str | None, household: str) -> str:
    if device is None:
        return ADMIN
    roles = _dep(deps, "roles_of", household, default=None) or {}
    return str(roles.get(device, "owner")) if isinstance(roles, dict) else "owner"


# ====================================================================== crypto: keys, signatures, attestation
def load_public_key(spki_b64: str):
    """X.509 SubjectPublicKeyInfo (DER, base64 — what Android's PublicKey.getEncoded() gives) or PEM. P-256 only."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    text = str(spki_b64 or "").strip()
    try:
        if text.startswith("-----BEGIN"):
            pub = serialization.load_pem_public_key(text.encode())
        else:
            pub = serialization.load_der_public_key(_b64(text, 4096))
    except Exception:  # noqa: BLE001
        raise ValueError("That isn't a public key Guardian can read.") from None
    if not isinstance(pub, ec.EllipticCurvePublicKey) or pub.curve.name != "secp256r1":
        raise ValueError("The key must be an EC P-256 key from the phone's secure hardware.")
    return pub


def spki_der(pub) -> bytes:
    from cryptography.hazmat.primitives import serialization
    return pub.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def verify_signature(spki_b64: str, message: bytes, signature: bytes) -> bool:
    """ECDSA P-256 / SHA-256. DER signatures (Android's SHA256withECDSA) and raw 64-byte r||s are both accepted."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
    try:
        pub = load_public_key(spki_b64)
    except ValueError:
        return False
    sig = signature
    if len(sig) == 64:
        sig = encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big"))
    try:
        pub.verify(sig, message, ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def check_attestation(chain: Any, pub) -> str:
    """'none' without a chain; 'chain_ok' when the leaf carries the enrolled key, each certificate is signed by the
    next and the leaf has the Android key-attestation extension ('chain_ok_no_extension' without it). The Google
    root is not pinned, so this proves consistency, not hardware. Raises ValueError for a chain that contradicts
    itself or the key."""
    if not chain:
        return "none"
    from cryptography import x509
    if not isinstance(chain, list) or len(chain) > 8:
        raise ValueError("The key certificate chain should be a list of up to 8 certificates.")
    try:
        certs = [x509.load_der_x509_certificate(_b64(c)) for c in chain]
    except Exception:  # noqa: BLE001
        raise ValueError("The key certificate chain couldn't be read.") from None
    if spki_der(certs[0].public_key()) != spki_der(pub):
        raise ValueError("The key certificate is for a different key.")
    for child, parent in zip(certs, certs[1:]):
        try:
            child.verify_directly_issued_by(parent)
        except Exception:  # noqa: BLE001
            raise ValueError("The key certificate chain doesn't link up.") from None
    has_ext = any(e.oid.dotted_string == ATTESTATION_OID for e in certs[0].extensions)
    return "chain_ok" if has_ext else "chain_ok_no_extension"


# ====================================================================== keys + presence
def _finish_recovery(store, member: str) -> None:
    rows = store.q("SELECT * FROM identity_key_recovery WHERE member=? AND status='pending' AND activates<=?", (member, _now()))
    if not rows:
        return
    rec = rows[0]
    store.x("UPDATE identity_key_recovery SET status='done' WHERE member=?", (member,))
    try:
        out = enrol_key(store, rec["household"], member, rec["public_key"], json.loads(rec["chain_json"] or "null"), rec["label"])
        record_action(store, rec["household"], member, "human", "identity_key", "fingerprint key", "recovered", False,
                      f"new key after a {RECOVERY_HOURS} h wait; attestation: {out['attestation']}")
    except Exception:  # noqa: BLE001 - a bad stored key must not break presence checks
        log.exception("key recovery failed")


def recovery_state(store, member: str) -> dict | None:
    rows = store.q("SELECT requested, activates FROM identity_key_recovery WHERE member=? AND status='pending'", (member,))
    if not rows:
        return None
    return {"pending": True, "requested": rows[0]["requested"], "activates_at": rows[0]["activates"],
            "seconds_left": max(0, rows[0]["activates"] - _now())}


def active_key(store, member: str):
    _finish_recovery(store, member)
    r = store.q("SELECT * FROM identity_keys WHERE member=? AND revoked=0 ORDER BY id DESC LIMIT 1", (member,))
    return r[0] if r else None


def enrolled(store, member: str | None) -> bool:
    return bool(member) and active_key(store, member) is not None


def web_stepup_on(store, household: str) -> bool:
    r = store.q("SELECT web_stepup FROM identity_household WHERE household=?", (household,))
    return bool(r and r[0]["web_stepup"])


def enrol_key(store, household: str, member: str, spki_b64: str, chain: Any = None, label: str | None = None) -> dict:
    pub = load_public_key(spki_b64)
    attestation = check_attestation(chain, pub)
    der = spki_der(pub)
    b64 = base64.b64encode(der).decode()
    now = _now()
    store.x("UPDATE identity_keys SET revoked=1 WHERE member=? AND revoked=0", (member,))
    kid = store.x("INSERT INTO identity_keys(member,household,public_key,key_hash,label,attestation,created) VALUES(?,?,?,?,?,?,?)",
                  (member, household, b64, hashlib.sha256(der).hexdigest(), _scrub(label, 40), attestation, now))
    return {"key_id": kid, "enrolled": True, "attestation": attestation, "device": device_tag(member), "created": now}


def _mint_token(store, household: str, member: str, action: str, method: str) -> str:
    tok = "gp_" + secrets.token_urlsafe(32)
    now = _now()
    store.x("INSERT INTO identity_presence(token_hash,member,household,action,method,created,expires) VALUES(?,?,?,?,?,?,?)",
            (_sha(tok), member, household, action, method, now, now + PRESENCE_TTL_S))
    return tok


def _consume(store, token: str, action: str, member: str) -> str | None:
    """The method ('key' | 'password' | 'phone_approval') when the token is valid for this action and member, unused
    and unexpired — and marks it used (race-safe). None otherwise."""
    if not token or len(token) > 200:
        return None
    now, marker, th = _now(), secrets.token_hex(8), _sha(token.strip())
    store.x("UPDATE identity_presence SET used_ts=?, marker=? WHERE token_hash=? AND used_ts IS NULL AND expires>=? "
            "AND action=? AND member=?", (now, marker, th, now, action, member))
    r = store.q("SELECT method, marker FROM identity_presence WHERE token_hash=?", (th,))
    return r[0]["method"] if r and r[0]["marker"] == marker else None


def _refuse(action: str, admin: bool) -> HTTPException:
    how = "password_or_phone" if admin else "fingerprint"
    msg = (f"To {ACTIONS.get(action, 'do this')}, confirm it's you first: type your Security Center password again, "
           "or approve on your phone." if admin else
           f"To {ACTIONS.get(action, 'do this')}, confirm it's you with your fingerprint first.")
    return HTTPException(403, detail={"message": msg, "presence": "required", "action": action, "how": how},
                         headers={"X-Guardian-Presence-Required": action})


def check_presence(deps: dict, who: str | None, action: str, token: str | None, household: str | None = None) -> dict:
    """The imperative form of require_presence. `who` = the device id, or None for the admin session.
    -> {"presence": "verified"|"not_enrolled", "method", "action", "member", "household"}; raises a 403 when a
    presence token is required and missing, used, expired or bound to something else."""
    store = deps["store"]
    household = household or household_for(deps, who)
    member = who if who is not None else ADMIN
    base = {"action": action, "member": member, "household": household, "method": None}
    if who is None:
        if not web_stepup_on(store, household):
            return {**base, "presence": NOT_ENROLLED}
    elif not enrolled(store, who):
        return {**base, "presence": NOT_ENROLLED}
    method = _consume(store, token or "", action, member)
    if method:
        return {**base, "presence": VERIFIED, "method": method}
    record_action(store, household, member, "human", action, None, "refused", False,
                  "a presence check was needed and " + ("an invalid token was sent" if token else "none was sent"))
    raise _refuse(action, who is None)


def require_presence(deps: dict, action: str):
    """A FastAPI dependency for a sensitive route. A phone with an enrolled key must send a fresh presence token for
    `action` in the X-Guardian-Presence header; the admin session must too once the household turned web step-up
    on. Anyone else passes with presence "not_enrolled" (backward compatible). A caller that is neither a linked
    phone nor the admin passes through to the route's own auth. Resolves to the check_presence dict."""
    if action not in ACTIONS:
        raise ValueError(f"unknown presence action {action!r}")
    store = deps["store"]
    store.ensure(SCHEMA)                         # other modules mount before this one
    sd, sa = soft(deps["device_auth"]), soft(deps["require_auth"])

    async def dep(device=Depends(sd), admin=Depends(sa), x_guardian_presence: str | None = Header(default=None)):
        if device is not _DENIED:
            return check_presence(deps, str(device), action, x_guardian_presence)
        if admin is not _DENIED:
            return check_presence(deps, None, action, x_guardian_presence)
        return {"presence": "none", "action": action, "member": None, "household": "home", "method": None}
    dep.__name__ = f"require_presence_{action}"
    return dep


def admin_presence(action: str):
    """The same check for an admin-only route mounted outside the feature layer (the circle's role change). It finds
    the feature deps through the app; before the identity module is mounted it passes ('unavailable')."""
    if action not in ACTIONS:
        raise ValueError(f"unknown presence action {action!r}")

    async def dep(request: Request, x_guardian_presence: str | None = Header(default=None)):
        deps = _registry.get(id(request.app))
        if deps is None or deps.get("app") is not request.app:
            return {"presence": "unavailable", "action": action, "member": ADMIN, "household": "home", "method": None}
        return check_presence(deps, None, action, x_guardian_presence, household="home")
    dep.__name__ = f"admin_presence_{action}"
    return dep


def record_circle_role(app, pres: dict | None, target: str | None) -> None:
    """The circle's admin role change, written to the ledger through the feature store of this app."""
    deps = _registry.get(id(app))
    if deps is not None and deps.get("app") is app and pres and pres.get("presence") in (VERIFIED, NOT_ENROLLED):
        record_presence(deps["store"], pres, target, "changed")


def record_presence(store, pres: dict | None, target: str | None = None, status: str = "done", detail: str | None = None) -> None:
    """Write a presence-checked human action to the ledger (call it after the route succeeded)."""
    if not pres or not pres.get("member"):
        return
    record_action(store, pres.get("household") or "home", pres["member"], "human", pres.get("action") or "change", target,
                  status, pres.get("presence") == VERIFIED, detail)


def purchase_fingerprint_on(store, member: str | None) -> bool:
    """The member's 'Confirm with fingerprint' setting for purchase approvals (default off)."""
    if not member:
        return False
    r = _q(store, "SELECT purchase_fingerprint FROM identity_settings WHERE member=?", (member,))
    return bool(r and r[0]["purchase_fingerprint"])


def new_challenge(store, household: str, member: str, action: str, kind: str = "device", web_id: str | None = None) -> dict:
    now = _now()
    cid, nonce = uuid.uuid4().hex, secrets.token_urlsafe(24)
    store.x("INSERT INTO identity_challenges(id,member,household,action,nonce,kind,web_id,created,expires) VALUES(?,?,?,?,?,?,?,?,?)",
            (cid, member, household, action, nonce, kind, web_id, now, now + CHALLENGE_TTL_S))
    tag = device_tag(member)
    return {"challenge_id": cid, "nonce": nonce, "action": action, "device": tag, "message": f"{nonce}|{action}|{tag}",
            "expires_in": CHALLENGE_TTL_S, "label": f"Confirm it's you to {ACTIONS[action]}"}


def verify_challenge(store, member: str, challenge_id: str, signature_b64: str) -> dict:
    """Any attempt uses the challenge up (one signature per challenge). -> the reply for /verify."""
    now, marker = _now(), secrets.token_hex(8)
    rows = store.q("SELECT * FROM identity_challenges WHERE id=?", (str(challenge_id)[:64],))
    if not rows or rows[0]["member"] != member:
        raise HTTPException(404, "That confirmation request isn't for this phone. Start again.")
    ch = rows[0]
    store.x("UPDATE identity_challenges SET status='used', marker=? WHERE id=? AND status='pending' AND expires>=?",
            (marker, ch["id"], now))
    if store.q("SELECT marker FROM identity_challenges WHERE id=?", (ch["id"],))[0]["marker"] != marker:
        raise HTTPException(410, "That confirmation request has expired or was already used. Start again.")
    key = active_key(store, member)
    if key is None:
        raise HTTPException(409, detail={"message": "This phone has no fingerprint key set up yet.", "presence": NOT_ENROLLED})
    try:
        sig = _b64(signature_b64, 512)
    except ValueError:
        raise HTTPException(400, "The signature couldn't be read.") from None
    msg = f"{ch['nonce']}|{ch['action']}|{device_tag(member)}".encode()
    if not verify_signature(key["public_key"], msg, sig):
        record_action(store, ch["household"], member, "human", ch["action"], None, "refused", False, "the fingerprint signature didn't match")
        raise HTTPException(403, "That fingerprint check didn't match. Try again.")
    store.x("UPDATE identity_keys SET last_used=? WHERE id=?", (now, key["id"]))
    if ch["kind"] == "web":
        return _approve_web(store, ch, member)
    tok = _mint_token(store, ch["household"], member, ch["action"], "key")
    return {"presence_token": tok, "action": ch["action"], "expires_in": PRESENCE_TTL_S, "single_use": True,
            "header": PRESENCE_HEADER}


# ---------------- web fallback: password re-entry, or "Approve on your phone"
def _approve_web(store, ch, member: str) -> dict:
    now = _now()
    store.x("UPDATE identity_web_requests SET status='approved', decided_by=? WHERE id=? AND status='pending' AND expires>=?",
            (member, ch["web_id"], now))
    st = store.q("SELECT status, decided_by FROM identity_web_requests WHERE id=?", (ch["web_id"],))
    store.x("UPDATE identity_challenges SET status='closed' WHERE web_id=? AND status='pending'", (ch["web_id"],))
    ok = bool(st) and st[0]["status"] == "approved" and st[0]["decided_by"] == member
    if ok:
        record_action(store, ch["household"], member, "human", ch["action"], "Security Center on the web", "approved", True,
                      "approved a web change on this phone")
    return {"approved": ok, "action": ch["action"], "for": "web",
            "message": "Done — Security Center can go ahead." if ok else "That request was already answered or has expired."}


def _admin_password(deps: dict) -> str:
    fn = deps.get("admin_password")
    if callable(fn):
        try:
            return str(fn() or "")
        except Exception:  # noqa: BLE001
            return ""
    s = deps.get("settings")
    return str(getattr(s, "admin_password", "") or "") if s is not None else ""


def presence_by_password(deps: dict, household: str, action: str, password: str, client: str = "?") -> dict:
    now = time.time()
    if len(_pw_attempts) > 2000:
        _pw_attempts.clear()
    win = _pw_attempts[client]
    while win and win[0] < now - 60:
        win.popleft()
    if len(win) >= PASSWORD_TRIES_PER_MIN:
        raise HTTPException(429, "Too many tries. Wait a minute and try again.")
    win.append(now)
    real = _admin_password(deps)
    if not real or not hmac.compare_digest(str(password or "").encode(), real.encode()):
        record_action(deps["store"], household, ADMIN, "human", action, None, "refused", False, "the password didn't match")
        raise HTTPException(403, "That password doesn't match.")
    win.clear()
    tok = _mint_token(deps["store"], household, ADMIN, action, "password")
    return {"presence_token": tok, "action": action, "expires_in": PRESENCE_TTL_S, "single_use": True, "header": PRESENCE_HEADER}


def approvers(store, deps: dict, household: str, member: str | None = None) -> list[str]:
    """Enrolled phones that may approve a web change: the named member's own phone, else every owner / verifier
    phone with a key. Never a caregiver."""
    rows = store.q("SELECT DISTINCT member FROM identity_keys WHERE household=? AND revoked=0", (household,))
    phones = [r["member"] for r in rows if r["member"] != ADMIN]
    if member:
        phones = [p for p in phones if p == member]
    return [p for p in phones if _role(deps, p, household) != "caregiver"]


async def request_web_approval(deps: dict, household: str, action: str, member: str | None = None) -> dict:
    store = deps["store"]
    targets = approvers(store, deps, household, member)
    if not targets:
        raise HTTPException(409, "No phone has fingerprint confirmation set up yet. Type your Security Center password instead.")
    now, wid = _now(), uuid.uuid4().hex
    store.x("INSERT INTO identity_web_requests(id,household,action,created,expires) VALUES(?,?,?,?,?)",
            (wid, household, action, now, now + CHALLENGE_TTL_S))
    for t in targets:
        new_challenge(store, household, t, action, kind="web", web_id=wid)
        try:
            await call(deps["notify"], t, "identity_approval",
                       f"Security Center on the web wants to {ACTIONS[action]}. If that's you, open Guardian and approve "
                       "with your fingerprint. If not, tap Deny.", escalate=False)
        except Exception:  # noqa: BLE001
            log.exception("approval push failed")
    return {"request_id": wid, "action": action, "expires_in": CHALLENGE_TTL_S, "sent_to": len(targets),
            "message": "Approve on your phone: open Guardian and confirm with your fingerprint."}


def poll_web_approval(store, household: str, wid: str) -> dict:
    rows = store.q("SELECT * FROM identity_web_requests WHERE id=? AND household=?", (str(wid)[:64], household))
    if not rows:
        raise HTTPException(404, "No such approval request")
    w, now = rows[0], _now()
    status = w["status"]
    if status == "pending" and w["expires"] < now:
        store.x("UPDATE identity_web_requests SET status='expired' WHERE id=? AND status='pending'", (w["id"],))
        status = "expired"
    out = {"request_id": w["id"], "action": w["action"], "status": status, "seconds_left": max(0, w["expires"] - now)}
    if status == "approved" and not w["issued"]:
        store.x("UPDATE identity_web_requests SET issued=1 WHERE id=? AND issued=0", (w["id"],))
        out.update(presence_token=_mint_token(store, household, ADMIN, w["action"], "phone_approval"),
                   expires_in=PRESENCE_TTL_S, single_use=True, header=PRESENCE_HEADER)
    elif status == "approved":
        out["message"] = "Already handed over. Ask again if you need another."
    elif status == "denied":
        out["message"] = "It was turned down on the phone."
    return out


def pending_approvals(store, member: str) -> list[dict]:
    now = _now()
    rows = store.q("SELECT c.* FROM identity_challenges c JOIN identity_web_requests w ON w.id=c.web_id WHERE c.member=? "
                   "AND c.kind='web' AND c.status='pending' AND c.expires>=? AND w.status='pending' ORDER BY c.created DESC",
                   (member, now))
    tag = device_tag(member)
    return [{"challenge_id": r["id"], "nonce": r["nonce"], "action": r["action"], "device": tag,
             "message": f"{r['nonce']}|{r['action']}|{tag}", "expires_in": max(0, r["expires"] - now),
             "label": f"Security Center on the web wants to {ACTIONS.get(r['action'], 'make a change')}"} for r in rows]


def deny_approval(store, member: str, challenge_id: str) -> dict:
    rows = store.q("SELECT * FROM identity_challenges WHERE id=? AND member=? AND kind='web'", (str(challenge_id)[:64], member))
    if not rows:
        raise HTTPException(404, "No such approval request")
    ch = rows[0]
    store.x("UPDATE identity_web_requests SET status='denied', decided_by=? WHERE id=? AND status='pending'", (member, ch["web_id"]))
    store.x("UPDATE identity_challenges SET status='closed' WHERE web_id=? AND status='pending'", (ch["web_id"],))
    record_action(store, ch["household"], member, "human", ch["action"], "Security Center on the web", "denied", False,
                  "turned down a web change on this phone")
    return {"ok": True, "denied": True, "message": "Turned down. If you didn't expect this, tell your family."}


# ====================================================================== settings
def settings_of(store, deps: dict, member: str, household: str) -> dict:
    r = store.q("SELECT * FROM identity_settings WHERE member=?", (member,))
    lfc = r[0]["let_family_check"] if r else None
    if lfc is None:                                       # default: on for verifiers, off for everyone else
        lfc = _role(deps, member, household) == "verifier"
    return {"let_family_check": bool(lfc), "purchase_fingerprint": bool(r and r[0]["purchase_fingerprint"]),
            "enrolled": enrolled(store, member)}


def set_settings(store, deps: dict, member: str, household: str, body: dict) -> dict:
    cur = settings_of(store, deps, member, household)
    lfc = bool(body["let_family_check"]) if "let_family_check" in body else cur["let_family_check"]
    pf = bool(body["purchase_fingerprint"]) if "purchase_fingerprint" in body else cur["purchase_fingerprint"]
    store.x("INSERT INTO identity_settings(member,household,let_family_check,purchase_fingerprint,updated) VALUES(?,?,?,?,?) "
            "ON CONFLICT(member) DO UPDATE SET let_family_check=excluded.let_family_check, "
            "purchase_fingerprint=excluded.purchase_fingerprint, updated=excluded.updated",
            (member, household, int(lfc), int(pf), _now()))
    return settings_of(store, deps, member, household)


# ====================================================================== verify a contact
def people(store, deps: dict, household: str, exclude: str | None = None) -> list[dict]:
    """Family phones that could be checked, with whether they allow it."""
    roles = _dep(deps, "roles_of", household, default=None)
    roles = roles if isinstance(roles, dict) else {}
    linked = _dep(deps, "linked_devices", household, default=None) or []
    names = {d.get("device"): d.get("name") for d in linked if isinstance(d, dict) and d.get("kind") in (None, "phone")}
    devices: list[str] = []
    for d in list(roles) + [x for x in names if x] + [str(x) for x in (_dep(deps, "household_devices", household, default=None) or [])] + \
            [r["device"] for r in store.q("SELECT device FROM device_meta ORDER BY first_seen")] + \
            [r["member"] for r in store.q("SELECT member FROM identity_settings WHERE household=?", (household,))]:
        d = str(d)
        if d and d not in devices and d != exclude and not d.startswith(("lan:", "canary:")) and d != ADMIN \
                and household_for(deps, d) == household:
            devices.append(d)
    out = []
    for d in devices:
        lab = _label(store, d)
        if lab == "A family member" and names.get(d):
            lab = str(names[d])[:60]
        out.append({"member": d, "label": lab, "role": str(roles.get(d, "owner")),
                    "can_check": settings_of(store, deps, d, household)["let_family_check"]})
    return out


def _resolve(store, deps: dict, household: str, asker: str, claimed: str) -> dict:
    c = " ".join(str(claimed or "").split()).strip()
    if not c:
        raise HTTPException(400, "Who do they say they are? Pick the family member.")
    ppl = people(store, deps, household, exclude=asker)
    hit = [p for p in ppl if p["member"] == c] or [p for p in ppl if p["label"].lower() == c.lower()]
    if not hit:
        raise HTTPException(404, "Guardian couldn't find that person in your family circle.")
    if len(hit) > 1:
        raise HTTPException(409, "More than one family phone has that name. Pick the person from the list.")
    return hit[0]


async def start_verify(store, deps: dict, household: str, asker: str, claimed: str, channel: str, note: Any = None) -> dict:
    if channel not in CHANNELS:
        raise HTTPException(400, "How are they contacting you: call, text, email or in person?")
    who = _resolve(store, deps, household, asker, claimed)
    if not who["can_check"]:
        raise HTTPException(409, f"{who['label']} hasn't switched on \"Let my family check it's really me\". "
                                 "Call them back on the number you already have.")
    now = _now()
    pend = store.q("SELECT COUNT(*) n FROM identity_verifications WHERE asker=? AND status='waiting' AND expires>=?", (asker, now))[0]["n"]
    hour = store.q("SELECT COUNT(*) n FROM identity_verifications WHERE asker=? AND created>=?", (asker, now - 3600))[0]["n"]
    if pend >= VERIFY_PENDING_MAX or hour >= VERIFY_PER_HOUR:
        raise HTTPException(429, "Several checks are already waiting. Call them back on the number you already have.")
    vid = uuid.uuid4().hex
    store.x("INSERT INTO identity_verifications(id,household,asker,claimed,channel,note,created,expires) VALUES(?,?,?,?,?,?,?,?)",
            (vid, household, asker, who["member"], channel, _scrub(note, 120), now, now + VERIFY_CONTACT_TTL_S))
    asker_label = _label(store, asker)
    try:
        await call(deps["notify"], who["member"], "verify_contact",
                   f"Are you contacting {asker_label} right now by {CHANNELS[channel]}? Open Guardian to answer Yes, No or Not me.",
                   escalate=False)
    except Exception:  # noqa: BLE001
        log.exception("verify-contact push failed")
    record_action(store, household, asker, "human", "verify_contact", who["label"], "asked", False, f"by {CHANNELS[channel]}")
    return verify_view(store, deps, vid, asker)


def _expire_verify(store, row) -> str:
    if row["status"] == "waiting" and row["expires"] < _now():
        store.x("UPDATE identity_verifications SET status='timeout' WHERE id=? AND status='waiting'", (row["id"],))
        return "timeout"
    return row["status"]


def verify_view(store, deps: dict, vid: str, asker: str) -> dict:
    rows = store.q("SELECT * FROM identity_verifications WHERE id=?", (str(vid)[:64],))
    if not rows or rows[0]["asker"] != asker:
        raise HTTPException(404, "No such check")
    v = rows[0]
    status = _expire_verify(store, v)
    who, ch = _label(store, v["claimed"]), CHANNELS.get(v["channel"], v["channel"])
    sw = _safeword_set(store, v["household"])
    safe = {"set": sw, "ask": ("Ask them for the family safe word. A real family member knows it." if sw else
                               "Ask them something only the real person would know.")}
    if status == "waiting":
        msg = f"Waiting for {who} to answer on their own phone…"
        advice = ["Don't send money or codes while you wait."]
    elif status == "confirmed":
        msg = f"{who} says yes — it's really them contacting you by {ch}."
        advice = ["If they ask for money in a hurry, the family safe word still applies."]
    elif status == "not_them":
        msg = f"{who} says it is NOT them. Stop now — hang up or don't reply. Your family has been told."
        advice = ["Don't send money, gift cards or codes.", f"Call {who} back on the number you already have."]
    else:
        msg = "Couldn't confirm — call them back on the number you already have."
        advice = [safe["ask"], "Don't send money, gift cards or codes until you have spoken to them yourself."]
    return {"id": v["id"], "status": status, "answer": v["answer"], "claimed": who, "channel": v["channel"],
            "asked_ts": v["created"], "answered_ts": v["answered_ts"], "seconds_left": max(0, v["expires"] - _now()) if status == "waiting" else 0,
            "message": msg, "advice": advice, "safe_word": safe, "escalated": bool(v["escalated"])}


def _safeword_set(store, household: str) -> bool:
    return bool(_q(store, "SELECT 1 FROM safewords WHERE household=?", (household,)))


def inbox(store, member: str) -> list[dict]:
    now = _now()
    rows = store.q("SELECT * FROM identity_verifications WHERE claimed=? AND status='waiting' AND expires>=? ORDER BY created DESC",
                   (member, now))
    return [{"id": r["id"], "from": _label(store, r["asker"]), "channel": r["channel"],
             "question": f"Are you contacting {_label(store, r['asker'])} right now by {CHANNELS.get(r['channel'], r['channel'])}?",
             "note": r["note"], "asked_ts": r["created"], "seconds_left": max(0, r["expires"] - now), "answers": list(ANSWERS)}
            for r in rows]


async def answer_verify(store, deps: dict, member: str, vid: str, answer: str) -> dict:
    if answer not in ANSWERS:
        raise HTTPException(400, "The answer is yes, no or not_me")
    rows = store.q("SELECT * FROM identity_verifications WHERE id=?", (str(vid)[:64],))
    if not rows or rows[0]["claimed"] != member:
        raise HTTPException(404, "No such question for this phone")
    v = rows[0]
    if _expire_verify(store, v) != "waiting":
        raise HTTPException(409, "That question has closed already.")
    status = "confirmed" if answer == "yes" else "not_them"
    now = _now()
    store.x("UPDATE identity_verifications SET status=?, answer=?, answered_ts=? WHERE id=? AND status='waiting'",
            (status, answer, now, v["id"]))
    asker_l, me_l, ch = _label(store, v["asker"]), _label(store, member), CHANNELS.get(v["channel"], v["channel"])
    record_action(store, v["household"], member, "human", "verify_contact_answer", asker_l, answer, False, f"by {ch}")
    if status == "not_them":
        claim = (f"Someone contacting {asker_l} by {ch} claimed to be {me_l}. {me_l} says it wasn't them. "
                 f"Please call {asker_l} now.")
        try:
            await call(deps["notify"], v["asker"], "impersonation", claim, escalate=True)
            store.x("UPDATE identity_verifications SET escalated=1 WHERE id=?", (v["id"],))
        except Exception:  # noqa: BLE001
            log.exception("impersonation alert failed")
        record_action(store, v["household"], v["asker"], "human", "verify_contact", me_l, "not_them", False,
                      "the family was told about a possible impersonation")
    return {"ok": True, "status": status,
            "message": ("Thanks — they've been told it's really you." if status == "confirmed" else
                        f"Thanks — {asker_l} has been told it isn't you, and the family has been alerted.")}


# ====================================================================== official contact directory
_contacts_cache: dict[str, Any] = {}


def directory() -> dict:
    if "d" not in _contacts_cache:
        _contacts_cache["d"] = json.loads(CONTACTS_FILE.read_text(encoding="utf-8"))
    return _contacts_cache["d"]


def entry(eid: str) -> dict | None:
    return next((e for e in directory()["entries"] if e["id"] == eid), None)


def _digits(s: str) -> str:
    d = re.sub(r"\D", "", str(s or ""))
    return d[1:] if len(d) == 11 and d.startswith("1") else d


def _say(e: dict) -> str:
    if e.get("phones"):
        p = e["phones"][0]
        return (f"Hang up and call {e['name']} yourself at {p['number']} ({p['label']}). Don't use a number from the call, "
                "text or email — and the number on your card or bill is just as good.")
    return (f"Hang up. Go to {e['site']} yourself (type it in, don't click a link), or use the number on your card or bill. "
            f"{e['name']} doesn't list a phone number for this.")


def _public(e: dict, number_match: bool = False) -> dict:
    keep = ("id", "name", "kind", "site", "phones", "fraud_url", "freeze_url", "thaw_url", "never", "source", "verified", "note")
    out = {k: e[k] for k in keep if k in e}
    out["say"] = _say(e)
    if number_match:
        out["number_match"] = True
    return out


def official_lookup(q: str | None, limit: int = 8) -> dict:
    d = directory()
    text = " ".join(str(q or "").lower().split())[:200]
    base = {"q": text, "built": d.get("built"), "note": d.get("note")}
    if not text:
        return {**base, "matches": [_public(e) for e in d["entries"]], "all": True}
    digits = _digits(text)
    if len(digits) >= 7 and re.fullmatch(r"[\d\s()+.\-]+", text):
        hits = [e for e in d["entries"] if any(_digits(p["number"]) == digits for p in e.get("phones", []))]
        if hits:
            return {**base, "matches": [_public(e, True) for e in hits], "number_known": True,
                    "message": "That is one of the official numbers Guardian knows. If they called you, it can still be "
                               "faked — hang up and call that number yourself."}
        return {**base, "matches": [], "number_known": False,
                "message": "That number isn't one of the official numbers Guardian knows. Hang up and call the number on your "
                           "card, your bill or the organisation's own website."}
    norm = re.sub(r"[^a-z0-9& ]", " ", text)
    norm_sp = f" {' '.join(norm.split())} "
    scored = []
    for e in d["entries"]:
        best = 0
        names = [e["id"].replace("_", " "), e["name"].lower(), e.get("site", "").lower()] + [a.lower() for a in e.get("aliases", [])]
        for a in names:
            a_n = " ".join(re.sub(r"[^a-z0-9& ]", " ", a).split())
            if not a_n:
                continue
            if a_n == norm.strip():
                best = max(best, 100 + len(a_n))
            elif f" {a_n} " in norm_sp:
                best = max(best, 50 + len(a_n))            # "they said they were from chase bank"
            elif len(norm.strip()) >= 3 and a_n.startswith(norm.strip()):
                best = max(best, 30)
        if e.get("site") and e["site"].lower() in text:
            best = max(best, 90)
        if best:
            scored.append((best, e))
    scored.sort(key=lambda t: -t[0])
    out = {**base, "matches": [_public(e) for _, e in scored[:limit]]}
    if not scored:
        out["message"] = ("Guardian doesn't have that organisation's number. Hang up and call the number on your card, your bill "
                          "or the organisation's own website — never one from the call, text or email.")
    return out


def trusted_facts(kinds: tuple[str, ...] | None = None) -> list[str]:
    """One plain line per organisation for the guardian model (trusted, read from each organisation's own site)."""
    lines = []
    for e in directory()["entries"]:
        if kinds and e["kind"] not in kinds:
            continue
        phones = "; ".join(f"{p['label']}: {p['number']}" for p in e.get("phones", [])) or "no phone listed — use the website"
        never = (" Never: " + "; ".join(e["never"]) + ".") if e.get("never") else ""
        lines.append(f"{e['name']} ({e.get('site', '')}) — {phones}. Fraud page: {e.get('fraud_url') or e.get('freeze_url') or e.get('site')}.{never}")
    return lines


# ====================================================================== the identity vault (minimum data)
class VaultKey:
    """The secret salt for vault hashes: <DATA_DIR>/identity_vault.key, created once, 0600, never leaves the PC."""

    def __init__(self, data_dir: Path):
        data_dir.mkdir(parents=True, exist_ok=True)
        p = data_dir / VAULT_KEY_FILE
        if not p.exists():
            p.write_bytes(secrets.token_bytes(32))
            try:
                p.chmod(0o600)
            except OSError:
                pass
        self._k = hashlib.sha256(b"guardian-identity-vault:" + p.read_bytes()).digest()

    def h(self, kind: str, value: str) -> str:
        return hmac.new(self._k, f"{kind}:{value}".encode(), hashlib.sha256).hexdigest()


def _data_dir(deps: dict) -> Path:
    s = deps.get("settings")
    d = getattr(s, "data_dir", None) if s is not None else None
    return Path(str(d)) if d else Path(os.environ.get("DATA_DIR") or "data")


def _vault_key(deps: dict) -> VaultKey:
    d = _data_dir(deps)
    k = _mounted.get(("vk", str(d)))
    if k is None:
        k = _mounted[("vk", str(d))] = VaultKey(d)
    return k


def _expires(v: Any) -> str | None:
    s = str(v or "").strip()
    if not s:
        return None
    m = re.fullmatch(r"(\d{4})-(\d{2})(?:-(\d{2}))?", s)
    if not m:
        raise ValueError("Write the expiry date like 2029-04-30 (or 2029-04).")
    y, mo = int(m.group(1)), int(m.group(2))
    if not (1 <= mo <= 12 and 1990 <= y <= 2100):
        raise ValueError("That expiry date doesn't look right.")
    day = int(m.group(3)) if m.group(3) else calendar.monthrange(y, mo)[1]
    if not 1 <= day <= calendar.monthrange(y, mo)[1]:
        raise ValueError("That expiry date doesn't look right.")
    return f"{y:04d}-{mo:02d}-{day:02d}"


def _last4(body: dict, digits_only: bool = True) -> str:
    raw = str(body.get("last4") or body.get("value") or "")
    chars = re.sub(r"\D", "", raw) if digits_only else re.sub(r"[^A-Za-z0-9]", "", raw).upper()
    if len(chars) < 4:
        raise ValueError("Enter at least the last 4 digits.")
    return chars[-4:]


def vault_item(kind: str, body: dict, vk: VaultKey | None) -> dict:
    """-> {masked_value, value_hash, issuer, expires}. The full value is used only here, in memory, and dropped."""
    issuer = " ".join(str(body.get("issuer") or "").split())[:60] or None
    expires = _expires(body.get("expires"))
    value_hash = None
    if kind == "ssn":
        d = re.sub(r"\D", "", str(body.get("value") or body.get("last4") or ""))
        if len(d) == 9:
            if d.startswith(("000", "666", "9")) or d[3:5] == "00" or d[5:] == "0000":
                raise ValueError("That doesn't look like a Social Security number.")
            value_hash = vk.h("ssn", d) if vk else None
        elif len(d) != 4:
            raise ValueError("Enter the full 9 digits (only the last 4 and a fingerprint of it are kept) or just the last 4.")
        masked = f"{DOT}-••-{d[-4:]}"
        issuer = None
    elif kind == "drivers_license":
        st = str(body.get("state") or "").strip().upper()
        if not re.fullmatch(r"[A-Z]{2}", st):
            raise ValueError("Which state issued the licence? Use the 2-letter code, like AL.")
        masked, issuer = f"{st} {DOT}{_last4(body, False)}", st
    elif kind == "passport":
        country = " ".join(str(body.get("country") or "").split())[:40]
        if not country:
            raise ValueError("Which country issued the passport?")
        if not expires:
            raise ValueError("When does the passport expire?")
        masked, issuer = f"{country} passport", country
    elif kind == "medicare":
        masked, issuer = f"{DOT}-{DOT}-{_last4(body, False)}", "Medicare"
    elif kind in ("bank", "card"):
        if not issuer:
            raise ValueError("Which bank or card company is it?")
        masked = f"{DOT} {_last4(body)}"
    elif kind == "phone":
        d = _digits(str(body.get("value") or ""))
        if not 10 <= len(d) <= 15:
            raise ValueError("Enter the whole phone number, like 256-555-0142.")
        masked, value_hash = f"{DOT}-{DOT}-{d[-4:]}", (vk.h("phone", d) if vk else None)
    elif kind == "email":
        e = str(body.get("value") or "").strip().lower()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", e):
            raise ValueError("That doesn't look like an email address.")
        local, _, dom = e.partition("@")
        masked, value_hash = f"{local[:1]}{DOT}@{dom}", (vk.h("email", e) if vk else None)
    else:
        raise ValueError("Pick what kind of item this is.")
    return {"masked_value": masked, "value_hash": value_hash, "issuer": issuer, "expires": expires}


def vault_save(store, deps: dict, household: str, member: str, body: dict) -> dict:
    kind = str(body.get("kind") or "").strip().lower()
    if kind not in VAULT_KINDS:
        raise HTTPException(400, "Pick what kind of item this is: " + ", ".join(VAULT_KINDS))
    needs_hash = kind in ("ssn", "phone", "email") and bool(body.get("value"))
    try:
        it = vault_item(kind, body, _vault_key(deps) if needs_hash else None)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    notes, now = _scrub(body.get("notes"), 200), _now()
    iid = body.get("id")
    if iid not in (None, ""):
        rows = store.q("SELECT id FROM identity_vault WHERE id=? AND member=?", (int(iid), member))
        if not rows:
            raise HTTPException(404, "That item isn't in your vault")
        store.x("UPDATE identity_vault SET kind=?, masked_value=?, value_hash=?, issuer=?, expires=?, notes=?, updated=? WHERE id=?",
                (kind, it["masked_value"], it["value_hash"], it["issuer"], it["expires"], notes, now, int(iid)))
        item_id = int(iid)
    else:
        if store.q("SELECT COUNT(*) n FROM identity_vault WHERE member=?", (member,))[0]["n"] >= 60:
            raise HTTPException(409, "Your vault is full. Remove something first.")
        item_id = store.x("INSERT INTO identity_vault(member,household,kind,masked_value,value_hash,issuer,expires,notes,created,updated) "
                          "VALUES(?,?,?,?,?,?,?,?,?,?)",
                          (member, household, kind, it["masked_value"], it["value_hash"], it["issuer"], it["expires"], notes, now, now))
    return _vault_row(store.q("SELECT * FROM identity_vault WHERE id=?", (item_id,))[0])


def _vault_row(r) -> dict:
    return {"id": r["id"], "kind": r["kind"], "label": VAULT_KINDS.get(r["kind"], r["kind"]), "masked": r["masked_value"],
            "issuer": r["issuer"], "expires": r["expires"], "notes": r["notes"], "has_hash": bool(r["value_hash"]),
            "updated": r["updated"]}


def vault_match(store, deps: dict, kind: str, value: str) -> list[str]:
    """Members whose vault holds this SSN / phone / email (for leak matching). The value is hashed, never stored."""
    if kind not in ("ssn", "phone", "email"):
        return []
    v = str(value or "").strip().lower()
    v = re.sub(r"\D", "", v) if kind == "ssn" else (_digits(v) if kind == "phone" else v)
    h = _vault_key(deps).h(kind, v)
    return sorted({r["member"] for r in store.q("SELECT member FROM identity_vault WHERE kind=? AND value_hash=?", (kind, h))})


def freezes(store, member: str) -> list[dict]:
    have = {r["bureau"]: r for r in store.q("SELECT bureau, status, ts FROM identity_freezes WHERE member=?", (member,))}
    out = []
    for bid, (_w, name) in BUREAUS.items():
        e = entry(bid) or {}
        r = have.get(bid)
        out.append({"bureau": bid, "name": e.get("name", name), "status": r["status"] if r else "unknown",
                    "since": r["ts"] if r else None, "freeze_url": e.get("freeze_url"),
                    "thaw_url": e.get("thaw_url") or e.get("freeze_url"),
                    "phone": (e.get("phones") or [{}])[0].get("number")})
    return out


def set_freeze(store, household: str, member: str, bureau: str, status: str) -> dict:
    if bureau not in BUREAUS:
        raise HTTPException(400, "Which bureau? " + ", ".join(BUREAUS))
    if status not in FREEZE_STATUSES:
        raise HTTPException(400, "The status is frozen, thawed, unknown or not_needed")
    store.x("INSERT INTO identity_freezes(member,household,bureau,status,ts) VALUES(?,?,?,?,?) ON CONFLICT(member,bureau) "
            "DO UPDATE SET status=excluded.status, ts=excluded.ts", (member, household, bureau, status, _now()))
    return next(f for f in freezes(store, member) if f["bureau"] == bureau)


def _checked(store, member: str, item: str, now: int) -> bool:
    r = store.q("SELECT done_ts FROM identity_checklist WHERE member=? AND item=?", (member, item))
    if item == "ip_pin":          # a new IP PIN every calendar year
        return bool(r) and time.gmtime(r[0]["done_ts"]).tm_year == time.gmtime(now).tm_year
    if item == "port_out_pin" and not r:
        acct = _q(store, "SELECT 1 FROM account_checklist WHERE device=? AND item='port_out_pin' AND done=1", (member,))
        return bool(acct)
    return bool(r)


def set_checklist(store, member: str, item: str, done: bool) -> dict:
    if item not in CHECKLIST:
        raise HTTPException(400, "The item is " + " or ".join(CHECKLIST))
    if done:
        store.x("INSERT OR REPLACE INTO identity_checklist(member,item,done_ts) VALUES(?,?,?)", (member, item, _now()))
    else:
        store.x("DELETE FROM identity_checklist WHERE member=? AND item=?", (member, item))
    return checklist(store, member)


def checklist(store, member: str, now: int | None = None) -> dict:
    now = now or _now()
    return {k: {"text": v, "done": _checked(store, member, k, now)} for k, v in CHECKLIST.items()}


def reminders(store, member: str, now: int | None = None) -> list[dict]:
    now = now or _now()
    out: list[dict] = []
    today = time.strftime("%Y-%m-%d", time.gmtime(now))
    soon = time.strftime("%Y-%m-%d", time.gmtime(now + 90 * DAY))
    for r in store.q("SELECT * FROM identity_vault WHERE member=? AND expires IS NOT NULL ORDER BY expires", (member,)):
        what = VAULT_KINDS.get(r["kind"], r["kind"])
        if r["expires"] < today:
            out.append({"id": f"expiry:{r['id']}", "kind": "expiry", "urgent": True, "due": r["expires"],
                        "text": f"Your {what.lower()} ({r['masked_value']}) expired on {r['expires']}. Renew it through the office that issued it."})
        elif r["expires"] <= soon:
            out.append({"id": f"expiry:{r['id']}", "kind": "expiry", "urgent": False, "due": r["expires"],
                        "text": f"Your {what.lower()} ({r['masked_value']}) expires on {r['expires']}. Start the renewal now."})
    if not _checked(store, member, "ip_pin", now):
        jan = time.gmtime(now).tm_mon == 1
        out.append({"id": "ip_pin", "kind": "ip_pin", "urgent": jan, "url": IP_PIN_URL,
                    "text": ("It's January: get this year's IRS Identity Protection PIN before you file. "
                             if jan else "Get an IRS Identity Protection PIN — a new one comes every January. ")
                            + "It stops anyone else filing a tax return in your name."})
    fz = freezes(store, member)
    for f in fz:
        if f["status"] in ("unknown", "thawed"):
            out.append({"id": f"freeze:{f['bureau']}", "kind": "freeze", "urgent": f["bureau"] in ("equifax", "experian", "transunion"),
                        "url": f["freeze_url"], "phone": f["phone"],
                        "text": (f"Freeze your credit at {f['name']} again — it's thawed." if f["status"] == "thawed" else
                                 f"Freeze your credit at {f['name']}. It's free, and nobody can open credit in your name while it's on.")})
        elif f["status"] == "frozen" and f["since"] and now - f["since"] > 365 * DAY:
            out.append({"id": f"freeze_age:{f['bureau']}", "kind": "freeze_age", "urgent": False, "url": f["thaw_url"],
                        "text": f"Your {f['name']} freeze is over a year old. Check it's still on, and that you can find its PIN or sign-in "
                                "for when you need to lift it."})
    if not _checked(store, member, "port_out_pin", now):
        carrier = None
        for r in store.q("SELECT issuer FROM identity_vault WHERE member=? AND kind='phone' AND issuer IS NOT NULL", (member,)):
            hit = official_lookup(r["issuer"], 1)["matches"]
            if hit and hit[0]["kind"] == "carrier":
                carrier = hit[0]
                break
        out.append({"id": "port_out_pin", "kind": "port_out_pin", "urgent": False,
                    "url": carrier.get("fraud_url") if carrier else None,
                    "text": "Ask your phone carrier for a port-out (number transfer) PIN. It stops a thief moving your number to "
                            "their phone. Call the number on your bill or use the carrier's own app."})
    return out


def vault_view(store, deps: dict, member: str, household: str) -> dict:
    items = [_vault_row(r) for r in store.q("SELECT * FROM identity_vault WHERE member=? ORDER BY kind, id", (member,))]
    return {"items": items, "kinds": [{"id": k, "label": v} for k, v in VAULT_KINDS.items()],
            "reminders": reminders(store, member), "freezes": freezes(store, member), "checklist": checklist(store, member),
            "presence_action": "vault_edit",
            "note": "Guardian keeps only masked values (like •••-••-1234) and a fingerprint of the full number for leak "
                    "matching. The full number is never stored."}


# ====================================================================== the Identity Shield score
def _alias_count(store, member: str) -> int:
    for t in ALIAS_TABLES:
        cols = {r["name"] for r in _q(store, f"PRAGMA table_info({t})")}
        if "member" not in cols:
            continue
        where = "member=?"
        if "status" in cols:
            where += " AND COALESCE(status,'active') NOT IN ('disabled','deleted','off')"
        elif "enabled" in cols:
            where += " AND enabled=1"
        r = _q(store, f"SELECT COUNT(*) n FROM {t} WHERE {where}", (member,))
        if r:
            return int(r[0]["n"])
    return 0


def score(store, deps: dict, member: str, household: str, now: int | None = None) -> dict:
    now = now or _now()
    st = settings_of(store, deps, member, household)
    parts: list[dict] = []

    def part(pid, label, points, mx, nxt):
        parts.append({"id": pid, "label": label, "points": int(round(points)), "max": mx, "done": points >= mx,
                      "next": None if points >= mx else nxt})

    part("stepup", "Confirm it's you with your fingerprint", 20 if st["enrolled"] else 0, 20,
         "Turn on fingerprint confirmation: Guardian app → Protect → Identity → Confirm it's me.")
    part("verify_contact", "Family can check it's really you", 10 if st["let_family_check"] else 0, 10,
         "Switch on \"Let my family check it's really me\" under Protect → Identity.")
    fz = {f["bureau"]: f["status"] for f in freezes(store, member)}
    fpts = sum(w for b, (w, _n) in BUREAUS.items() if fz.get(b) in ("frozen", "not_needed"))
    open_b = [BUREAUS[b][1] for b in ("equifax", "experian", "transunion") if fz.get(b) not in ("frozen", "not_needed")]
    part("freezes", "Credit freezes", fpts, 30,
         f"Freeze your credit at {', '.join(open_b)} — free, and it blocks new accounts in your name." if open_b else
         "Freeze the specialty files too (Innovis, NCTUE, ChexSystems) — Protect → Identity → Credit freezes.")
    kinds = {r["kind"] for r in store.q("SELECT kind FROM identity_vault WHERE member=?", (member,))}
    want = [("ssn" in kinds), bool({"drivers_license", "passport"} & kinds), ("phone" in kinds), ("email" in kinds)]
    expired = store.q("SELECT COUNT(*) n FROM identity_vault WHERE member=? AND expires IS NOT NULL AND expires<?",
                      (member, time.strftime("%Y-%m-%d", time.gmtime(now))))[0]["n"]
    part("vault", "Identity vault", max(0, 15 * sum(want) / 4 - 5 * min(expired, 1)), 15,
         "Renew the expired document in your vault." if expired and all(want) else
         "Add your key items to the vault (last 4 digits only): Social Security, licence or passport, phone, email.")
    part("port_out_pin", "Phone number lock (port-out PIN)", 5 if _checked(store, member, "port_out_pin", now) else 0, 5,
         "Ask your phone carrier for a port-out PIN, then tick it off under Protect → Identity.")
    part("ip_pin", "IRS Identity Protection PIN (this year)", 5 if _checked(store, member, "ip_pin", now) else 0, 5,
         "Get this year's IRS Identity Protection PIN, then tick it off under Protect → Identity.")
    scans = _q(store, "SELECT COUNT(*) n FROM exposure_scans WHERE member=?", (member,))
    if scans and scans[0]["n"]:
        open_f = _q(store, "SELECT COUNT(*) n FROM exposure_findings WHERE member=? AND kind IN ('breach','paste') "
                           "AND status IN ('open','fixing')", (member,))
        n_open = int(open_f[0]["n"]) if open_f else 0
        part("exposure", "Leaks fixed (My exposure)", max(0, 10 - 3 * n_open), 10,
             f"Fix the {n_open} open leak{'s' if n_open != 1 else ''} under Protect → My exposure.")
    else:
        part("exposure", "Leaks fixed (My exposure)", 0, 10, "Run a check under Protect → My exposure.")
    part("aliases", "Email aliases in use", 5 if _alias_count(store, member) else 0, 5,
         "Use an email alias for shops and sign-ups: Protect → Identity → Email aliases.")
    total = max(0, min(100, sum(p["points"] for p in parts)))
    level = "strong" if total >= 80 else "fair" if total >= 50 else "needs_work"
    return {"score": total, "level": level, "parts": parts,
            "next_steps": [p["next"] for p in sorted(parts, key=lambda p: -(p["max"] - p["points"])) if p["next"]][:3]}


def member_summary(store, deps: dict, member: str, household: str) -> dict:
    s = score(store, deps, member, household)
    st = settings_of(store, deps, member, household)
    since = _now() - 30 * DAY
    vc = store.q("SELECT status, COUNT(*) n FROM identity_verifications WHERE asker=? AND created>=? GROUP BY status", (member, since))
    vcd = {r["status"]: r["n"] for r in vc}
    fz = freezes(store, member)
    return {**s, "enrolled": st["enrolled"], "keys": store.q("SELECT COUNT(*) n FROM identity_keys WHERE member=? AND revoked=0",
                                                             (member,))[0]["n"],
            "let_family_check": st["let_family_check"], "purchase_fingerprint": st["purchase_fingerprint"],
            "vault_items": store.q("SELECT COUNT(*) n FROM identity_vault WHERE member=?", (member,))[0]["n"],
            "freezes": {"frozen": sum(1 for f in fz if f["status"] == "frozen"), "of": len(fz)},
            "reminders": len(reminders(store, member)),
            "ledger_30d": store.q("SELECT COUNT(*) n FROM identity_actions WHERE member=? AND ts>=?", (member, since))[0]["n"],
            "verify_contact_30d": {"asked": sum(vcd.values()), "confirmed": vcd.get("confirmed", 0),
                                   "not_them": vcd.get("not_them", 0), "timeout": vcd.get("timeout", 0)}}


def layer_fact(store, deps: dict, member: str, label_possessive: str, household: str = "home") -> tuple[bool, str | None]:
    """The assurance 'identity' layer: fingerprint confirmation on and an Identity Shield score of at least 60."""
    if not enrolled(store, member):
        return (False, f"{label_possessive} hasn't turned on fingerprint confirmation — Guardian app → Protect → Identity "
                       "→ Confirm it's me.")
    s = score(store, deps, member, household)
    if s["score"] < 60:
        nxt = s["next_steps"][0] if s["next_steps"] else "open Guardian app → Protect → Identity."
        return (False, f"The Identity Shield score on {label_possessive} is {s['score']} of 100 — next: {nxt}")
    return (True, None)


# ====================================================================== the action ledger
def record_action(store, household: str, member: str, actor: str, action: str, target: str | None = None,
                  status: str = "done", presence: bool = False, detail: str | None = None) -> int:
    """Every action taken for a member (actor 'human' | 'ai'). Targets and details are scrubbed of long numbers."""
    try:
        return store.x("INSERT INTO identity_actions(member,household,ts,actor,action,target,status,presence,detail) VALUES(?,?,?,?,?,?,?,?,?)",
                       (str(member)[:80], household or "home", _now(), "ai" if actor == "ai" else "human", str(action)[:40],
                        _scrub(target, 120), str(status)[:20], int(bool(presence)), _scrub(detail, 200)))
    except Exception:  # noqa: BLE001 - bookkeeping must never fail the action itself
        log.exception("identity ledger write failed")
        return 0


def ledger(store, member: str | None, household: str, days: int = 90, limit: int = 200) -> dict:
    since = _now() - max(1, min(days, LEDGER_KEEP_DAYS)) * DAY
    if member:
        rows = store.q("SELECT * FROM identity_actions WHERE member=? AND ts>=? ORDER BY ts DESC, id DESC LIMIT ?", (member, since, limit))
    else:
        rows = store.q("SELECT * FROM identity_actions WHERE household=? AND ts>=? ORDER BY ts DESC, id DESC LIMIT ?", (household, since, limit))
    entries = [{"id": r["id"], "ts": r["ts"], "member": r["member"], "who": _label(store, r["member"]), "actor": r["actor"],
                "action": r["action"], "label": ACTIONS.get(r["action"], r["action"].replace("_", " ")), "target": r["target"],
                "status": r["status"], "presence": bool(r["presence"]), "detail": r["detail"]} for r in rows]
    return {"entries": entries, "days": days,
            "counts": {"total": len(entries), "by_ai": sum(1 for e in entries if e["actor"] == "ai"),
                       "with_presence": sum(1 for e in entries if e["presence"]),
                       "refused": sum(1 for e in entries if e["status"] == "refused")}}


def ledger_stats(store, household: str, since: int) -> dict:
    """For the transparency report: counts only."""
    rows = _q(store, "SELECT actor, presence, status, COUNT(*) n FROM identity_actions WHERE household=? AND ts>=? "
                     "GROUP BY actor, presence, status", (household, since))
    out = {"actions": 0, "by_ai": 0, "with_presence": 0, "refused": 0}
    for r in rows:
        n = int(r["n"])
        out["actions"] += n
        out["by_ai"] += n if r["actor"] == "ai" else 0
        out["with_presence"] += n if r["presence"] else 0
        out["refused"] += n if r["status"] == "refused" else 0
    vc = _q(store, "SELECT status, COUNT(*) n FROM identity_verifications WHERE household=? AND created>=? GROUP BY status", (household, since))
    vd = {r["status"]: int(r["n"]) for r in vc}
    out["verify_contact"] = {"asked": sum(vd.values()), "confirmed": vd.get("confirmed", 0), "not_them": vd.get("not_them", 0),
                             "timeout": vd.get("timeout", 0)}
    out["keys"] = int((_q(store, "SELECT COUNT(*) n FROM identity_keys WHERE household=? AND revoked=0", (household,)) or [{"n": 0}])[0]["n"])
    return out


def purge(store) -> None:
    now = _now()
    store.x("DELETE FROM identity_challenges WHERE created<?", (now - DAY,))
    store.x("DELETE FROM identity_presence WHERE created<?", (now - DAY,))
    store.x("DELETE FROM identity_web_requests WHERE created<?", (now - DAY,))
    store.x("DELETE FROM identity_verifications WHERE created<?", (now - VERIFY_KEEP_DAYS * DAY,))
    store.x("DELETE FROM identity_actions WHERE ts<?", (now - LEDGER_KEEP_DAYS * DAY,))


# ====================================================================== family summary (counts only)
def summary(store, household: str) -> dict:
    deps = _mounted.get("deps") or {"store": store}
    members = {r["member"] for r in store.q("SELECT member FROM identity_keys WHERE household=? AND revoked=0", (household,))}
    members |= {r["member"] for r in store.q("SELECT member FROM identity_vault WHERE household=?", (household,))}
    members |= {r["member"] for r in store.q("SELECT member FROM identity_settings WHERE household=?", (household,))}
    members.discard(ADMIN)
    scores = []
    for m in sorted(members):
        try:
            scores.append({"label": _label(store, m), "score": score(store, deps, m, household)["score"]})
        except Exception:  # noqa: BLE001
            log.exception("identity score failed")
    since = _now() - 30 * DAY
    st = ledger_stats(store, household, since)
    return {"members": len(scores), "enrolled": st["keys"], "scores": scores,
            "average": round(sum(s["score"] for s in scores) / len(scores)) if scores else None,
            "verify_contact_30d": st["verify_contact"]["asked"], "impersonation_30d": st["verify_contact"]["not_them"],
            "actions_30d": st["actions"], "by_ai_30d": st["by_ai"], "web_stepup": web_stepup_on(store, household)}


# ====================================================================== routes
def mount(r, deps: dict):
    store, device_auth, require_auth = deps["store"], deps["device_auth"], deps["require_auth"]
    store.ensure(SCHEMA)
    _mounted["deps"] = deps
    deps["identity_mounted"] = True              # the assurance 'identity' layer applies only where this module is mounted
    _register(deps)
    either = device_or_admin(device_auth, require_auth)
    hh = lambda device: household_for(deps, device)  # noqa: E731

    def _action(body: dict) -> str:
        a = str((body or {}).get("action") or "").strip()
        if a not in ACTIONS:
            raise HTTPException(400, "Unknown action. One of: " + ", ".join(ACTIONS))
        return a

    # ---------------- keys + challenges
    @r.post("/api/f/identity/keys")
    async def identity_keys_add(body: dict = Body(...), device: str = Depends(device_auth),
                                x_guardian_presence: str | None = Header(default=None)):
        household = hh(device)
        pres = None
        if enrolled(store, device):              # replacing a key needs the old one (or the admin removes it first)
            if not x_guardian_presence and (body or {}).get("recover"):
                try:
                    return await _start_recovery(household, device, body or {})
                except ValueError as e:
                    raise HTTPException(400, str(e)) from None
            if not x_guardian_presence:
                raise HTTPException(409, detail={"message": "This phone already has a fingerprint key. Confirm with it to "
                                                            "replace it, ask the Security Center admin to remove it, or "
                                                            f"request a new key (it switches on after {RECOVERY_HOURS} hours).",
                                                 "presence": "required", "action": "identity_key", "recover": True,
                                                 "recover_hours": RECOVERY_HOURS})
            pres = check_presence(deps, device, "identity_key", x_guardian_presence, household)
        try:
            out = enrol_key(store, household, device, (body or {}).get("public_key_spki_b64") or (body or {}).get("public_key"),
                            (body or {}).get("attestation_chain"), (body or {}).get("label"))
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        store.touch_device(device)
        store.x("UPDATE identity_key_recovery SET status='superseded' WHERE member=? AND status='pending'", (device,))
        record_action(store, household, device, "human", "identity_key", "fingerprint key", "replaced" if pres else "enrolled",
                      bool(pres), f"attestation: {out['attestation']}")
        return out

    async def _start_recovery(household: str, device: str, body: dict) -> JSONResponse:
        pub = load_public_key(body.get("public_key_spki_b64") or body.get("public_key"))
        check_attestation(body.get("attestation_chain"), pub)
        now = _now()
        store.x("INSERT OR REPLACE INTO identity_key_recovery(member,household,public_key,chain_json,label,requested,activates,status) "
                "VALUES(?,?,?,?,?,?,?,'pending')",
                (device, household, base64.b64encode(spki_der(pub)).decode(), json.dumps(body.get("attestation_chain")),
                 _scrub(body.get("label"), 40), now, now + RECOVERY_HOURS * 3600))
        record_action(store, household, device, "human", "identity_key", "fingerprint key", "recovery_requested", False,
                      f"switches on in {RECOVERY_HOURS} h unless cancelled")
        who = _label(store, device)
        text = (f"A new fingerprint key was requested for {who}'s phone. It switches on in {RECOVERY_HOURS} hours. If that "
                "wasn't you, open Guardian, Identity, and tap Cancel, or remove the key in Security Center.")
        for t in {device, *approvers(store, deps, household)}:
            try:
                await call(deps["notify"], t, "identity_key_recovery", text, escalate=False)
            except Exception:  # noqa: BLE001
                log.exception("recovery notice failed")
        return JSONResponse({"pending": True, **(recovery_state(store, device) or {}), "message": text}, status_code=202)

    @r.post("/api/f/identity/keys/recovery/cancel")
    async def identity_recovery_cancel(device: str = Depends(device_auth)):
        household = hh(device)
        had = recovery_state(store, device) is not None
        store.x("UPDATE identity_key_recovery SET status='cancelled' WHERE member=? AND status='pending'", (device,))
        if had:
            record_action(store, household, device, "human", "identity_key", "fingerprint key", "recovery_cancelled", False, None)
        return {"ok": True, "cancelled": had, "recovery": None}

    @r.get("/api/f/identity/keys")
    async def identity_keys_list(device: str = Depends(device_auth)):
        rows = store.q("SELECT id, label, attestation, created, last_used FROM identity_keys WHERE member=? AND revoked=0", (device,))
        return {"enrolled": bool(rows), "device": device_tag(device), "recovery": recovery_state(store, device),
                "keys": [{"key_id": x["id"], "label": x["label"], "attestation": x["attestation"], "created": x["created"],
                          "last_used": x["last_used"]} for x in rows]}

    phone_key_presence = require_presence(deps, "identity_key")

    @r.delete("/api/f/identity/keys/{key_id}")
    async def identity_keys_del(key_id: int, me: str | None = Depends(either), pres: dict = Depends(phone_key_presence)):
        household = hh(me)
        rows = store.q("SELECT * FROM identity_keys WHERE id=? AND revoked=0", (key_id,))
        if not rows or (me is not None and rows[0]["member"] != me) or rows[0]["household"] != household:
            raise HTTPException(404, "No such key")
        store.x("UPDATE identity_keys SET revoked=1 WHERE id=?", (key_id,))
        record_action(store, household, rows[0]["member"], "human", "identity_key", "fingerprint key", "removed",
                      pres.get("presence") == VERIFIED, "removed by Security Center" if me is None else None)
        return {"ok": True, "enrolled": enrolled(store, rows[0]["member"]), "presence": pres["presence"]}

    @r.post("/api/f/identity/challenge")
    async def identity_challenge(body: dict = Body(...), device: str = Depends(device_auth)):
        action = _action(body)
        if not enrolled(store, device):
            raise HTTPException(409, detail={"message": "Set up fingerprint confirmation on this phone first.", "presence": NOT_ENROLLED})
        n = store.q("SELECT COUNT(*) n FROM identity_challenges WHERE member=? AND created>=?", (device, _now() - 60))[0]["n"]
        if n >= CHALLENGES_PER_MIN:
            raise HTTPException(429, "Too many tries. Wait a minute and try again.")
        purge(store)
        return new_challenge(store, hh(device), device, action)

    @r.post("/api/f/identity/verify")
    async def identity_verify(body: dict = Body(...), device: str = Depends(device_auth)):
        b = body or {}
        return verify_challenge(store, device, str(b.get("challenge_id") or ""), b.get("signature_b64") or b.get("signature"))

    @r.get("/api/f/identity/actions")
    async def identity_actions_list(_: str | None = Depends(either)):
        return {"actions": [{"id": k, "label": f"Confirm it's you to {v}"} for k, v in ACTIONS.items()],
                "header": PRESENCE_HEADER, "ttl_s": PRESENCE_TTL_S, "message_format": "<nonce>|<action>|<device>",
                "algorithm": "ECDSA P-256 with SHA-256 (DER or raw r||s, base64)"}

    # ---------------- settings
    @r.get("/api/f/identity/settings")
    async def identity_settings_get(device: str = Depends(device_auth)):
        return settings_of(store, deps, device, hh(device))

    settings_presence = require_presence(deps, "identity_settings")

    @r.post("/api/f/identity/settings")
    async def identity_settings_set(body: dict = Body(...), device: str = Depends(device_auth),
                                    pres: dict = Depends(settings_presence)):
        out = set_settings(store, deps, device, hh(device), body or {})
        record_presence(store, pres, ", ".join(k for k in ("let_family_check", "purchase_fingerprint") if k in (body or {})) or None)
        return {**out, "presence": pres["presence"]}

    # ---------------- web fallback
    @r.get("/api/f/identity/approvals")
    async def identity_approvals(device: str = Depends(device_auth)):
        return {"approvals": pending_approvals(store, device)}

    @r.post("/api/f/identity/approvals/{challenge_id}/deny")
    async def identity_approval_deny(challenge_id: str, device: str = Depends(device_auth)):
        return deny_approval(store, device, challenge_id)

    @r.get("/api/f/identity/web")
    async def identity_web_get(_: Any = Depends(require_auth)):
        return {"stepup": web_stepup_on(store, "home"), "enrolled_phones": len(approvers(store, deps, "home")),
                "header": PRESENCE_HEADER}

    web_presence = require_presence(deps, "web_stepup")

    @r.post("/api/f/identity/web")
    async def identity_web_set(body: dict = Body(...), _: Any = Depends(require_auth), pres: dict = Depends(web_presence)):
        on = bool((body or {}).get("stepup"))
        store.x("INSERT INTO identity_household(household,web_stepup,updated) VALUES(?,?,?) ON CONFLICT(household) DO UPDATE "
                "SET web_stepup=excluded.web_stepup, updated=excluded.updated", ("home", int(on), _now()))
        record_presence(store, pres, "confirm admin changes " + ("on" if on else "off"))
        return {"stepup": on, "presence": pres["presence"]}

    @r.post("/api/f/identity/presence/password")
    async def identity_presence_password(request: Request, body: dict = Body(...), _: Any = Depends(require_auth)):
        ip = request.client.host if request.client else "?"
        return presence_by_password(deps, "home", _action(body), str((body or {}).get("password") or ""), ip)

    @r.post("/api/f/identity/presence/request")
    async def identity_presence_request(body: dict = Body(...), _: Any = Depends(require_auth)):
        member = (body or {}).get("member")
        return await request_web_approval(deps, "home", _action(body), str(member) if member else None)

    @r.get("/api/f/identity/presence/request/{wid}")
    async def identity_presence_poll(wid: str, _: Any = Depends(require_auth)):
        return poll_web_approval(store, "home", wid)

    # ---------------- verify a contact
    @r.get("/api/f/identity/verify-contact/people")
    async def identity_vc_people(device: str = Depends(device_auth)):
        return {"people": people(store, deps, hh(device), exclude=device), "channels": [{"id": k, "label": v} for k, v in CHANNELS.items()]}

    @r.post("/api/f/identity/verify-contact")
    async def identity_vc_start(body: dict = Body(...), device: str = Depends(device_auth)):
        b = body or {}
        store.touch_device(device)
        return await start_verify(store, deps, hh(device), device, str(b.get("claimed") or ""), str(b.get("channel") or ""), b.get("note"))

    @r.get("/api/f/identity/verify-contact/inbox")
    async def identity_vc_inbox(device: str = Depends(device_auth)):
        return {"requests": inbox(store, device)}

    @r.get("/api/f/identity/verify-contact/{vid}")
    async def identity_vc_get(vid: str, device: str = Depends(device_auth)):
        return verify_view(store, deps, vid, device)

    @r.post("/api/f/identity/verify-contact/{vid}/answer")
    async def identity_vc_answer(vid: str, body: dict = Body(...), device: str = Depends(device_auth)):
        return await answer_verify(store, deps, device, vid, str((body or {}).get("answer") or "").strip().lower())

    # ---------------- official contacts
    @r.get("/api/f/identity/official")
    async def identity_official(q: str | None = None, _: str | None = Depends(either)):
        return official_lookup(q)

    # ---------------- vault
    vault_presence = require_presence(deps, "vault_edit")

    @r.get("/api/f/identity/vault")
    async def identity_vault_get(device: str = Depends(device_auth)):
        return JSONResponse(vault_view(store, deps, device, hh(device)), headers={"Cache-Control": "no-store"})

    @r.post("/api/f/identity/vault")
    async def identity_vault_set(body: dict = Body(...), device: str = Depends(device_auth), pres: dict = Depends(vault_presence)):
        if (body or {}).get("member") not in (None, "", device):
            raise HTTPException(403, "You can only add to your own vault, from your own phone.")
        item = vault_save(store, deps, hh(device), device, body or {})
        record_presence(store, pres, f"{item['label']} {item['masked']}", "changed" if (body or {}).get("id") else "added")
        return {"ok": True, "item": item, "presence": pres["presence"]}

    @r.delete("/api/f/identity/vault/{item_id}")
    async def identity_vault_del(item_id: int, device: str = Depends(device_auth), pres: dict = Depends(vault_presence)):
        rows = store.q("SELECT * FROM identity_vault WHERE id=? AND member=?", (item_id, device))
        if not rows:
            raise HTTPException(404, "That item isn't in your vault")
        store.x("DELETE FROM identity_vault WHERE id=?", (item_id,))
        record_presence(store, pres, f"{VAULT_KINDS.get(rows[0]['kind'], rows[0]['kind'])} {rows[0]['masked_value']}", "removed")
        return {"ok": True, "presence": pres["presence"]}

    @r.post("/api/f/identity/freezes")
    async def identity_freeze_set(body: dict = Body(...), device: str = Depends(device_auth)):
        b = body or {}
        f = set_freeze(store, hh(device), device, str(b.get("bureau") or "").lower(), str(b.get("status") or "").lower())
        record_action(store, hh(device), device, "human", "freeze_status", f["name"], f["status"])
        return {"ok": True, "freeze": f, "freezes": freezes(store, device)}

    @r.post("/api/f/identity/checklist")
    async def identity_checklist_set(body: dict = Body(...), device: str = Depends(device_auth)):
        b = body or {}
        return {"ok": True, "checklist": set_checklist(store, device, str(b.get("item") or ""), bool(b.get("done", True)))}

    # ---------------- score + ledger
    @r.get("/api/f/identity/summary")
    async def identity_summary(device: str = Depends(device_auth)):
        store.touch_device(device)
        return member_summary(store, deps, device, hh(device))

    @r.get("/api/f/identity/ledger")
    async def identity_ledger(days: int = 90, member: str | None = None, me: str | None = Depends(either)):
        if me is not None and member not in (None, "", me):
            raise HTTPException(403, "You can see what Guardian did for you. Ask them to open their own list.")
        return ledger(store, me if me is not None else (member or None), hh(me), days)

    return None
