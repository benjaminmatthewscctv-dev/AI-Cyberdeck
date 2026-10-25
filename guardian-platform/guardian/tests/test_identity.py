"""Part 8 module A — Identity Shield: step-up keys and presence tokens, the web fallback, verify-a-contact, the
official directory, the minimum-data vault, the score, the ledger, and the hooks in docs / exposure / purchases /
circle / assurance / people. No network: keys are made locally with `cryptography`."""
import asyncio
import base64
import calendar
import json
import os
import re
import time
from types import SimpleNamespace

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.x509.oid import NameOID
from fastapi import Depends

from features_harness import DAD, DEV, build
from guardian.guardian_features import assurance, docs, identity, people, purchases, budget
from guardian.guardian_features.identity import ACTIONS, device_tag

PW = "test-admin-pw"
ROLES = {"moms-phone": "owner", "dads-phone": "verifier", "aunts-phone": "caregiver"}
AUNT = {"Authorization": "Bearer aunts-phone"}
SSN = "123-45-6789"


def setup(tmp_path, *mods, roles=None, **extra):
    r = ROLES if roles is None else roles
    deps_extra = {"settings": SimpleNamespace(data_dir=tmp_path, admin_password=PW), "roles_of": lambda h: dict(r), **extra}
    c, admin, store, sent, deps, res = build(tmp_path, people, docs, *mods, identity, extra_deps=deps_extra)
    store.touch_device("moms-phone", label="Mom")
    store.touch_device("dads-phone", label="Sam")
    identity._pw_attempts.clear()
    return c, admin, store, sent, deps


class Phone:
    """A phone with a P-256 key standing in for the Android Keystore key."""

    def __init__(self, c, headers):
        self.c, self.h = c, headers
        self.key = ec.generate_private_key(ec.SECP256R1())

    def spki(self, key=None):
        pub = (key or self.key).public_key()
        return base64.b64encode(pub.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode()

    def enrol(self, **extra):
        r = self.c.post("/api/f/identity/keys", json={"public_key_spki_b64": self.spki(), **extra}, headers=self.h)
        assert r.status_code == 200, r.text
        return r.json()

    def sign(self, message: str, raw: bool = False) -> str:
        der = self.key.sign(message.encode(), ec.ECDSA(hashes.SHA256()))
        if raw:
            r, s = decode_dss_signature(der)
            der = r.to_bytes(32, "big") + s.to_bytes(32, "big")
        return base64.b64encode(der).decode()

    def token(self, action: str) -> str:
        ch = self.c.post("/api/f/identity/challenge", json={"action": action}, headers=self.h)
        assert ch.status_code == 200, ch.text
        ch = ch.json()
        v = self.c.post("/api/f/identity/verify", json={"challenge_id": ch["challenge_id"], "signature_b64": self.sign(ch["message"])},
                        headers=self.h)
        assert v.status_code == 200, v.text
        return v.json()["presence_token"]


def hp(headers, token):
    return {**headers, "X-Guardian-Presence": token}


# ====================================================================== 1. keys, challenges, presence tokens
def test_enrol_challenge_verify_and_token_rules(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    mom = Phone(c, DEV)
    assert c.post("/api/f/identity/challenge", json={"action": "payee_change"}, headers=DEV).status_code == 409   # not enrolled
    assert c.get("/api/f/identity/keys", headers=DEV).json()["enrolled"] is False
    out = mom.enrol(label="Pixel")
    assert out["enrolled"] and out["attestation"] == "none" and out["device"] == device_tag("moms-phone")
    # the challenge: the exact string to sign is nonce|action|device
    ch = c.post("/api/f/identity/challenge", json={"action": "payee_change"}, headers=DEV).json()
    assert ch["expires_in"] == 120 and ch["message"] == f"{ch['nonce']}|payee_change|{device_tag('moms-phone')}"
    assert "add or remove a known payee" in ch["label"]
    assert c.post("/api/f/identity/challenge", json={"action": "launch_rockets"}, headers=DEV).status_code == 400
    # a wrong signature fails and uses the challenge up
    bad = Phone(c, DEV).sign(ch["message"])
    r = c.post("/api/f/identity/verify", json={"challenge_id": ch["challenge_id"], "signature_b64": bad}, headers=DEV)
    assert r.status_code == 403
    r = c.post("/api/f/identity/verify", json={"challenge_id": ch["challenge_id"], "signature_b64": mom.sign(ch["message"])}, headers=DEV)
    assert r.status_code == 410                                                       # one signature per challenge
    # another phone can't use Mom's challenge
    ch = c.post("/api/f/identity/challenge", json={"action": "payee_change"}, headers=DEV).json()
    assert c.post("/api/f/identity/verify", json={"challenge_id": ch["challenge_id"], "signature_b64": mom.sign(ch["message"])},
                  headers=DAD).status_code == 404
    # signing a different message (another action) fails
    ch = c.post("/api/f/identity/challenge", json={"action": "payee_change"}, headers=DEV).json()
    forged = mom.sign(ch["message"].replace("payee_change", "vault_edit"))
    assert c.post("/api/f/identity/verify", json={"challenge_id": ch["challenge_id"], "signature_b64": forged}, headers=DEV).status_code == 403
    # raw r||s signatures are accepted as well as DER
    ch = c.post("/api/f/identity/challenge", json={"action": "payee_change"}, headers=DEV).json()
    v = c.post("/api/f/identity/verify", json={"challenge_id": ch["challenge_id"], "signature_b64": mom.sign(ch["message"], raw=True)},
               headers=DEV).json()
    assert v["presence_token"].startswith("gp_") and v["expires_in"] == 120 and v["single_use"] and v["header"] == "X-Guardian-Presence"
    # an expired challenge
    ch = c.post("/api/f/identity/challenge", json={"action": "payee_change"}, headers=DEV).json()
    store.x("UPDATE identity_challenges SET expires=? WHERE id=?", (int(time.time()) - 1, ch["challenge_id"]))
    assert c.post("/api/f/identity/verify", json={"challenge_id": ch["challenge_id"], "signature_b64": mom.sign(ch["message"])},
                  headers=DEV).status_code == 410
    # tokens are stored as hashes only
    assert v["presence_token"] not in json.dumps([dict(x) for x in store.q("SELECT * FROM identity_presence")])
    # the challenge rate limit
    codes = [c.post("/api/f/identity/challenge", json={"action": "vault_edit"}, headers=DEV).status_code for _ in range(12)]
    assert 429 in codes


def test_only_p256_keys_and_replacing_a_key_needs_the_old_one(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rsa_spki = base64.b64encode(rsa_key.public_key().public_bytes(serialization.Encoding.DER,
                                                                  serialization.PublicFormat.SubjectPublicKeyInfo)).decode()
    assert c.post("/api/f/identity/keys", json={"public_key_spki_b64": rsa_spki}, headers=DEV).status_code == 400
    p384 = ec.generate_private_key(ec.SECP384R1())
    assert c.post("/api/f/identity/keys", json={"public_key_spki_b64": Phone(c, DEV).spki(p384)}, headers=DEV).status_code == 400
    assert c.post("/api/f/identity/keys", json={"public_key_spki_b64": "not base64!!"}, headers=DEV).status_code == 400
    mom = Phone(c, DEV)
    mom.enrol()
    thief = Phone(c, DEV)
    r = c.post("/api/f/identity/keys", json={"public_key_spki_b64": thief.spki()}, headers=DEV)
    assert r.status_code == 409 and r.json()["detail"]["action"] == "identity_key"
    r = c.post("/api/f/identity/keys", json={"public_key_spki_b64": thief.spki()}, headers=hp(DEV, "gp_forged"))
    assert r.status_code == 403
    tok = mom.token("identity_key")
    assert c.post("/api/f/identity/keys", json={"public_key_spki_b64": thief.spki()}, headers=hp(DEV, tok)).status_code == 200
    mom.key = thief.key                                                              # the new key now signs
    assert mom.token("payee_change")
    # deleting the key needs the key; the admin may remove it (web step-up is off)
    kid = c.get("/api/f/identity/keys", headers=DEV).json()["keys"][0]["key_id"]
    assert c.delete(f"/api/f/identity/keys/{kid}", headers=DEV).status_code == 403
    assert c.delete(f"/api/f/identity/keys/{kid}", headers=DAD).status_code == 404                # not Dad's key
    r = admin.delete(f"/api/f/identity/keys/{kid}")
    assert r.status_code == 200 and r.json()["enrolled"] is False
    assert [e["status"] for e in identity.ledger(store, "moms-phone", "home")["entries"]][:1] == ["removed"]


def test_a_phone_that_lost_its_key_recovers_after_the_wait(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    mom = Phone(c, DEV)
    mom.enrol()
    Phone(c, DAD).enrol()
    new = Phone(c, DEV)                                   # a fingerprint was added: Android dropped the old key
    r = c.post("/api/f/identity/keys", json={"public_key_spki_b64": new.spki()}, headers=DEV)
    assert r.status_code == 409 and r.json()["detail"]["recover"] is True
    r = c.post("/api/f/identity/keys", json={"public_key_spki_b64": new.spki(), "recover": True}, headers=DEV)
    assert r.status_code == 202 and r.json()["pending"] and r.json()["seconds_left"] > 3600
    assert c.get("/api/f/identity/keys", headers=DEV).json()["recovery"]["pending"]
    told = {d for d, cat, *_ in sent if cat == "identity_key_recovery"}
    assert told == {"moms-phone", "dads-phone"}                       # the phone itself and the other enrolled verifier
    # until the wait is over the new key can't sign
    ch = c.post("/api/f/identity/challenge", json={"action": "payee_change"}, headers=DEV).json()
    assert c.post("/api/f/identity/verify", json={"challenge_id": ch["challenge_id"], "signature_b64": new.sign(ch["message"])},
                  headers=DEV).status_code == 403
    # cancelled from the phone: nothing switches on
    assert c.post("/api/f/identity/keys/recovery/cancel", headers=DEV).json()["cancelled"] is True
    store.x("UPDATE identity_key_recovery SET activates=0")
    assert c.get("/api/f/identity/keys", headers=DEV).json()["recovery"] is None
    # asked again and left alone: after the wait the new key is the phone's key
    c.post("/api/f/identity/keys", json={"public_key_spki_b64": new.spki(), "recover": True}, headers=DEV)
    store.x("UPDATE identity_key_recovery SET activates=?", (int(time.time()) - 1,))
    mom.key = new.key
    assert mom.token("payee_change")
    statuses = [e["status"] for e in identity.ledger(store, "moms-phone", "home")["entries"]]
    assert "recovered" in statuses and "recovery_requested" in statuses and "recovery_cancelled" in statuses
    # a bad key in a recovery request is refused
    assert c.post("/api/f/identity/keys", json={"public_key_spki_b64": "nope!!", "recover": True}, headers=DEV).status_code == 400


def _cert(subject_key, issuer_key, cn, issuer_cn, ca=False, ext=False):
    now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
    b = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
         .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer_cn)]))
         .public_key(subject_key.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(now).not_valid_after(now + __import__("datetime").timedelta(days=30))
         .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True))
    if ext:
        b = b.add_extension(x509.UnrecognizedExtension(x509.ObjectIdentifier(identity.ATTESTATION_OID), b"\x30\x00"), critical=False)
    return base64.b64encode(b.sign(issuer_key, hashes.SHA256()).public_bytes(serialization.Encoding.DER)).decode()


def test_attestation_chain_is_checked_for_consistency(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    mom = Phone(c, DEV)
    root = ec.generate_private_key(ec.SECP256R1())
    chain = [_cert(mom.key, root, "leaf", "root", ext=True), _cert(root, root, "root", "root", ca=True)]
    assert mom.enrol(attestation_chain=chain)["attestation"] == "chain_ok"
    dad = Phone(c, DAD)
    other = ec.generate_private_key(ec.SECP256R1())
    wrong_leaf = [_cert(other, root, "leaf", "root"), _cert(root, root, "root", "root", ca=True)]
    assert c.post("/api/f/identity/keys", json={"public_key_spki_b64": dad.spki(), "attestation_chain": wrong_leaf},
                  headers=DAD).status_code == 400
    unlinked = [_cert(dad.key, other, "leaf", "root"), _cert(root, root, "root", "root", ca=True)]
    assert c.post("/api/f/identity/keys", json={"public_key_spki_b64": dad.spki(), "attestation_chain": unlinked},
                  headers=DAD).status_code == 400
    assert dad.enrol(attestation_chain=[_cert(dad.key, root, "leaf", "root")])["attestation"] == "chain_ok_no_extension"


# ====================================================================== 2. require_presence on payees (backward compatible)
def test_payees_not_enrolled_then_fingerprint_required(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    r = c.post("/api/f/payees", json={"name": "Huntsville Utilities"}, headers=DEV)
    assert r.status_code == 200 and r.json()["presence"] == "not_enrolled"           # nothing changes before enrolment
    mom = Phone(c, DEV)
    mom.enrol()
    r = c.post("/api/f/payees", json={"name": "Plumber"}, headers=DEV)
    assert r.status_code == 403 and r.headers["X-Guardian-Presence-Required"] == "payee_change"
    assert r.json()["detail"]["presence"] == "required" and r.json()["detail"]["how"] == "fingerprint"
    tok = mom.token("payee_change")
    r = c.post("/api/f/payees", json={"name": "Plumber"}, headers=hp(DEV, tok))
    assert r.status_code == 200 and r.json()["presence"] == "verified"
    assert c.post("/api/f/payees", json={"name": "Roofer"}, headers=hp(DEV, tok)).status_code == 403          # single use
    assert c.post("/api/f/payees", json={"name": "Roofer"}, headers=hp(DEV, mom.token("vault_edit"))).status_code == 403   # bound to the action
    dad = Phone(c, DAD)
    dad.enrol()
    assert c.post("/api/f/payees", json={"name": "Roofer"}, headers=hp(DAD, mom.token("payee_change"))).status_code == 403  # bound to the phone
    expired = mom.token("payee_change")
    store.x("UPDATE identity_presence SET expires=?", (int(time.time()) - 1,))
    assert c.post("/api/f/payees", json={"name": "Roofer"}, headers=hp(DEV, expired)).status_code == 403
    pid = r.json()["payee"]["id"]
    assert c.delete(f"/api/f/payees/{pid}", headers=DEV).status_code == 403
    assert c.delete(f"/api/f/payees/{pid}", headers=hp(DEV, mom.token("payee_change"))).json() == {"ok": True, "presence": "verified"}
    # a caregiver is still refused by the caregiver guard, before any fingerprint
    assert c.post("/api/f/payees", json={"name": "x"}, headers=AUNT).status_code == 403
    led = identity.ledger(store, "moms-phone", "home")
    sts = [(e["action"], e["status"], e["presence"]) for e in led["entries"]]
    assert ("payee_change", "added", True) in sts and ("payee_change", "removed", True) in sts and ("payee_change", "refused", False) in sts
    assert ("payee_change", "added", False) in sts                                    # the first, not-enrolled add
    assert led["counts"]["refused"] >= 3


def test_presence_actions_list_and_dependency_rejects_unknown_actions(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    a = c.get("/api/f/identity/actions", headers=DEV).json()
    assert {x["id"] for x in a["actions"]} == set(ACTIONS) and a["header"] == "X-Guardian-Presence"
    assert a["message_format"] == "<nonce>|<action>|<device>"
    with pytest.raises(ValueError):
        identity.require_presence(deps, "nope")


# ====================================================================== 3. the web fallback
def test_web_stepup_password_and_phone_approval(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    app = deps["app"]

    @app.post("/x/role")
    async def fake_role(pres: dict = Depends(identity.admin_presence("circle_role"))):
        return pres

    assert c.post("/x/role").json()["presence"] == "not_enrolled"                    # web step-up off: as before
    assert c.get("/api/f/identity/web").status_code == 401
    assert admin.post("/api/f/identity/web", json={"stepup": True}).json() == {"stepup": True, "presence": "not_enrolled"}
    r = c.post("/x/role")
    assert r.status_code == 403 and r.json()["detail"]["how"] == "password_or_phone"
    # password re-entry
    assert admin.post("/api/f/identity/presence/password", json={"action": "circle_role", "password": "wrong"}).status_code == 403
    assert c.post("/api/f/identity/presence/password", json={"action": "circle_role", "password": PW}).status_code == 401
    tok = admin.post("/api/f/identity/presence/password", json={"action": "circle_role", "password": PW}).json()["presence_token"]
    r = c.post("/x/role", headers={"X-Guardian-Presence": tok})
    assert r.status_code == 200 and r.json()["presence"] == "verified" and r.json()["method"] == "password"
    assert c.post("/x/role", headers={"X-Guardian-Presence": tok}).status_code == 403
    # a phone token is not an admin token
    mom = Phone(c, DEV)
    assert admin.post("/api/f/identity/presence/request", json={"action": "circle_role"}).status_code == 409      # no phone yet
    mom.enrol()
    assert c.post("/x/role", headers={"X-Guardian-Presence": mom.token("circle_role")}).status_code == 403
    # "Approve on your phone"
    sent.clear()
    req = admin.post("/api/f/identity/presence/request", json={"action": "circle_role"}).json()
    assert req["sent_to"] == 1 and sent[0][:2] == ("moms-phone", "identity_approval") and not sent[0][3]
    assert admin.get(f"/api/f/identity/presence/request/{req['request_id']}").json()["status"] == "pending"
    ap = c.get("/api/f/identity/approvals", headers=DEV).json()["approvals"]
    assert len(ap) == 1 and ap[0]["action"] == "circle_role" and "on the web" in ap[0]["label"]
    assert c.get("/api/f/identity/approvals", headers=DAD).json()["approvals"] == []
    v = c.post("/api/f/identity/verify", json={"challenge_id": ap[0]["challenge_id"], "signature_b64": mom.sign(ap[0]["message"])},
               headers=DEV).json()
    assert v["approved"] is True and "presence_token" not in v                        # the token goes to the web, not the phone
    poll = admin.get(f"/api/f/identity/presence/request/{req['request_id']}").json()
    assert poll["status"] == "approved" and poll["presence_token"]
    assert "presence_token" not in admin.get(f"/api/f/identity/presence/request/{req['request_id']}").json()   # handed over once
    r = c.post("/x/role", headers={"X-Guardian-Presence": poll["presence_token"]})
    assert r.json()["method"] == "phone_approval"
    # deny
    req = admin.post("/api/f/identity/presence/request", json={"action": "circle_role"}).json()
    ap = c.get("/api/f/identity/approvals", headers=DEV).json()["approvals"]
    assert c.post(f"/api/f/identity/approvals/{ap[0]['challenge_id']}/deny", headers=DEV).json()["denied"] is True
    assert admin.get(f"/api/f/identity/presence/request/{req['request_id']}").json()["status"] == "denied"
    # turning web step-up off needs presence
    assert admin.post("/api/f/identity/web", json={"stepup": False}).status_code == 403
    tok = admin.post("/api/f/identity/presence/password", json={"action": "web_stepup", "password": PW}).json()["presence_token"]
    assert admin.post("/api/f/identity/web", json={"stepup": False}, headers={"X-Guardian-Presence": tok}).json()["stepup"] is False
    # password tries are limited
    identity._pw_attempts.clear()
    codes = [admin.post("/api/f/identity/presence/password", json={"action": "circle_role", "password": "x"}).status_code for _ in range(7)]
    assert codes[:5] == [403] * 5 and codes[5:] == [429, 429]


def test_caregiver_phone_cannot_approve_web_changes(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    Phone(c, AUNT).enrol()
    assert admin.post("/api/f/identity/presence/request", json={"action": "vault_edit"}).status_code == 409


# ====================================================================== 4. verify a contact
def test_verify_contact_yes_no_timeout(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    ppl = {p["label"]: p for p in c.get("/api/f/identity/verify-contact/people", headers=DEV).json()["people"]}
    assert ppl["Sam"]["can_check"] is True and ppl["Sam"]["role"] == "verifier"       # on by default for verifiers
    assert "Mom" not in ppl                                                           # not yourself
    # Mom hasn't opted in, so Sam can't check her
    r = c.post("/api/f/identity/verify-contact", json={"claimed": "Mom", "channel": "call"}, headers=DAD)
    assert r.status_code == 409 and "Let my family check" in r.json()["detail"]
    assert c.post("/api/f/identity/verify-contact", json={"claimed": "Sam", "channel": "fax"}, headers=DEV).status_code == 400
    assert c.post("/api/f/identity/verify-contact", json={"claimed": "Nobody", "channel": "call"}, headers=DEV).status_code == 404
    sent.clear()
    v = c.post("/api/f/identity/verify-contact", json={"claimed": "Sam", "channel": "call", "note": "says he is in jail 256-555-0142"},
               headers=DEV).json()
    assert v["status"] == "waiting" and v["claimed"] == "Sam" and 0 < v["seconds_left"] <= 180
    assert sent == [("dads-phone", "verify_contact", "Are you contacting Mom right now by phone call? Open Guardian to answer Yes, No or Not me.", False)]
    assert "256-555-0142" not in json.dumps([dict(x) for x in store.q("SELECT * FROM identity_verifications")])
    box = c.get("/api/f/identity/verify-contact/inbox", headers=DAD).json()["requests"]
    assert box[0]["question"] == "Are you contacting Mom right now by phone call?" and box[0]["answers"] == ["yes", "no", "not_me"]
    assert c.get("/api/f/identity/verify-contact/inbox", headers=DEV).json()["requests"] == []
    assert c.post(f"/api/f/identity/verify-contact/{v['id']}/answer", json={"answer": "yes"}, headers=DEV).status_code == 404   # only Sam
    assert c.get(f"/api/f/identity/verify-contact/{v['id']}", headers=DAD).status_code == 404                                # only Mom polls
    assert c.post(f"/api/f/identity/verify-contact/{v['id']}/answer", json={"answer": "maybe"}, headers=DAD).status_code == 400
    assert c.post(f"/api/f/identity/verify-contact/{v['id']}/answer", json={"answer": "yes"}, headers=DAD).json()["status"] == "confirmed"
    got = c.get(f"/api/f/identity/verify-contact/{v['id']}", headers=DEV).json()
    assert got["status"] == "confirmed" and "really them" in got["message"]
    assert c.post(f"/api/f/identity/verify-contact/{v['id']}/answer", json={"answer": "no"}, headers=DAD).status_code == 409
    # "Not me" -> the family is told, through the court (escalate=True, category impersonation)
    sent.clear()
    v = c.post("/api/f/identity/verify-contact", json={"claimed": "dads-phone", "channel": "text"}, headers=DEV).json()
    c.post(f"/api/f/identity/verify-contact/{v['id']}/answer", json={"answer": "not_me"}, headers=DAD)
    alert = [s for s in sent if s[1] == "impersonation"]
    assert len(alert) == 1 and alert[0][0] == "moms-phone" and alert[0][3] is True and "says it wasn't them" in alert[0][2]
    got = c.get(f"/api/f/identity/verify-contact/{v['id']}", headers=DEV).json()
    assert got["status"] == "not_them" and got["escalated"] and "NOT them" in got["message"]
    # no answer in 3 minutes
    v = c.post("/api/f/identity/verify-contact", json={"claimed": "Sam", "channel": "email"}, headers=DEV).json()
    store.x("UPDATE identity_verifications SET expires=? WHERE id=?", (int(time.time()) - 1, v["id"]))
    got = c.get(f"/api/f/identity/verify-contact/{v['id']}", headers=DEV).json()
    assert got["status"] == "timeout" and got["message"] == "Couldn't confirm — call them back on the number you already have."
    assert got["safe_word"]["set"] is False and got["advice"][0] == got["safe_word"]["ask"]
    assert c.post(f"/api/f/identity/verify-contact/{v['id']}/answer", json={"answer": "yes"}, headers=DAD).status_code == 409
    # opting out from Sam's own phone
    c.post("/api/f/identity/settings", json={"let_family_check": False}, headers=DAD)
    assert c.post("/api/f/identity/verify-contact", json={"claimed": "Sam", "channel": "call"}, headers=DEV).status_code == 409
    s = identity.ledger_stats(store, "home", 0)["verify_contact"]
    assert s == {"asked": 3, "confirmed": 1, "not_them": 1, "timeout": 1}


def test_impersonation_is_hard_evidence_for_the_court():
    assert assurance.hard_evidence("impersonation", "Someone claimed to be Sam. Sam says it wasn't them.", None)


def test_verify_contact_is_rate_limited(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    codes = [c.post("/api/f/identity/verify-contact", json={"claimed": "Sam", "channel": "call"}, headers=DEV).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]


# ====================================================================== 5. the official directory
def test_official_directory_data_is_sourced_and_generic():
    d = identity.directory()
    ids = [e["id"] for e in d["entries"]]
    assert len(ids) == len(set(ids)) >= 30 and d["built"]
    for e in d["entries"]:
        assert e["kind"] in ("agency", "carrier", "bank", "card", "payment_app", "retailer", "tech", "bureau"), e["id"]
        assert e["source"].startswith("https://") and e["verified"] and e["aliases"], e["id"]
        assert (e.get("fraud_url") or e.get("freeze_url") or "").startswith("https://") or e.get("phones"), e["id"]
        for k in ("fraud_url", "freeze_url", "thaw_url"):
            assert e.get(k) is None or e[k].startswith("https://"), (e["id"], k)
        for p in e.get("phones", []):
            assert re.fullmatch(r"(1-)?\d{3}-\d{3}-\d{4}", p["number"]) and p["source"].startswith("https://") and p["label"], e["id"]
    for b in identity.BUREAUS:
        assert identity.entry(b)["freeze_url"].startswith("https://")
    assert not re.search(r"\bpartner\b", json.dumps(d), re.I)                         # a directory, not a showcase
    assert {"irs", "ssa", "medicare", "ftc", "fbi_ic3"} <= set(ids)


def test_official_lookup_callback_flow(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    r = c.get("/api/f/identity/official", params={"q": "They said they were from the IRS"}, headers=DEV).json()
    top = r["matches"][0]
    assert top["id"] == "irs" and top["phones"][0]["number"] == "800-829-1040"
    assert top["say"].startswith("Hang up and call IRS") and "800-829-1040" in top["say"]
    assert c.get("/api/f/identity/official", params={"q": "medicare"}, headers=DEV).json()["matches"][0]["id"] == "medicare"
    n = c.get("/api/f/identity/official", params={"q": "(800) 829-1040"}, headers=DEV).json()
    assert n["number_known"] is True and n["matches"][0]["id"] == "irs" and n["matches"][0]["number_match"]
    n = c.get("/api/f/identity/official", params={"q": "256-555-0142"}, headers=DEV).json()
    assert n["number_known"] is False and n["matches"] == [] and "isn't one of the official numbers" in n["message"]
    assert c.get("/api/f/identity/official", params={"q": "zzzz unknown org"}, headers=DEV).json()["matches"] == []
    assert len(admin.get("/api/f/identity/official").json()["matches"]) == len(identity.directory()["entries"])
    assert c.get("/api/f/identity/official").status_code == 401
    facts = identity.trusted_facts(("agency",))
    assert any(f.startswith("IRS") and "800-829-1040" in f for f in facts)


# ====================================================================== 6. the vault (minimum data)
def test_vault_keeps_masked_values_and_hashes_only(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    r = c.post("/api/f/identity/vault", json={"kind": "ssn", "value": SSN, "notes": "card in the safe, number 123456789"}, headers=DEV)
    assert r.status_code == 200 and r.json()["presence"] == "not_enrolled"
    item = r.json()["item"]
    assert item["masked"] == "•••-••-6789" and item["has_hash"] and "123456789" not in (item["notes"] or "")
    c.post("/api/f/identity/vault", json={"kind": "card", "issuer": "My card company", "value": "4111 1111 1111 1111"}, headers=DEV)
    c.post("/api/f/identity/vault", json={"kind": "phone", "value": "(256) 555-0142", "issuer": "Verizon"}, headers=DEV)
    c.post("/api/f/identity/vault", json={"kind": "email", "value": "Mom.Example@Mail.test"}, headers=DEV)
    c.post("/api/f/identity/vault", json={"kind": "drivers_license", "state": "al", "value": "D1234567", "expires": "2030-02"}, headers=DEV)
    assert c.post("/api/f/identity/vault", json={"kind": "passport", "country": "USA"}, headers=DEV).status_code == 400   # expiry needed
    assert c.post("/api/f/identity/vault", json={"kind": "ssn", "value": "12"}, headers=DEV).status_code == 400
    assert c.post("/api/f/identity/vault", json={"kind": "ssn", "value": "000-12-3456"}, headers=DEV).status_code == 400
    assert c.post("/api/f/identity/vault", json={"kind": "bank"}, headers=DEV).status_code == 400
    assert c.post("/api/f/identity/vault", json={"kind": "dna"}, headers=DEV).status_code == 400
    assert c.post("/api/f/identity/vault", json={"kind": "email", "value": "x@y.test", "member": "dads-phone"}, headers=DEV).status_code == 403
    v = c.get("/api/f/identity/vault", headers=DEV)
    assert v.headers["cache-control"] == "no-store"
    items = {i["kind"]: i for i in v.json()["items"]}
    assert items["card"]["masked"] == "••• 1111" and not items["card"]["has_hash"]
    assert items["phone"]["masked"] == "•••-•••-0142" and items["email"]["masked"] == "m•••@mail.test"
    assert items["drivers_license"]["masked"] == "AL •••4567" and items["drivers_license"]["expires"] == "2030-02-28"
    assert c.get("/api/f/identity/vault", headers=DAD).json()["items"] == []          # own vault only
    # nothing in the database (or the WAL) holds a full number
    store.x("PRAGMA wal_checkpoint(TRUNCATE)")
    raw = b"".join(p.read_bytes() for p in tmp_path.iterdir() if p.name.startswith("f.db"))
    for secret in (b"123456789", b"123-45-6789", b"4111111111111111", b"4111 1111", b"2565550142", b"mom.example", b"D1234567"):
        assert secret not in raw, secret
    # leak matching by hash
    assert identity.vault_match(store, deps, "ssn", SSN) == ["moms-phone"]
    assert identity.vault_match(store, deps, "phone", "+1 256 555 0142") == ["moms-phone"]
    assert identity.vault_match(store, deps, "email", "mom.example@mail.test") == ["moms-phone"]
    assert identity.vault_match(store, deps, "ssn", "987-65-4321") == []
    assert (tmp_path / "identity_vault.key").exists()
    # once a key is enrolled, adding / changing / deleting needs the fingerprint
    mom = Phone(c, DEV)
    mom.enrol()
    assert c.post("/api/f/identity/vault", json={"kind": "medicare", "value": "1EG4-TE5-MK73"}, headers=DEV).status_code == 403
    r = c.post("/api/f/identity/vault", json={"kind": "medicare", "value": "1EG4-TE5-MK73"}, headers=hp(DEV, mom.token("vault_edit")))
    assert r.json()["item"]["masked"] == "•••-•••-MK73" and r.json()["presence"] == "verified"
    iid = items["card"]["id"]
    assert c.delete(f"/api/f/identity/vault/{iid}", headers=DEV).status_code == 403
    assert c.delete(f"/api/f/identity/vault/{iid}", headers=hp(DAD, "x")).status_code == 404
    assert c.delete(f"/api/f/identity/vault/{iid}", headers=hp(DEV, mom.token("vault_edit"))).json()["ok"]
    upd = c.post("/api/f/identity/vault", json={"id": items["email"]["id"], "kind": "email", "value": "new@mail.test"},
                 headers=hp(DEV, mom.token("vault_edit"))).json()
    assert upd["item"]["masked"] == "n•••@mail.test" and upd["item"]["id"] == items["email"]["id"]


def test_reminders_freezes_and_checklist(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    soon = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 30 * 86400))
    c.post("/api/f/identity/vault", json={"kind": "passport", "country": "USA", "expires": soon}, headers=DEV)
    c.post("/api/f/identity/vault", json={"kind": "drivers_license", "state": "AL", "last4": "4567", "expires": "2001-01-31"}, headers=DEV)
    v = c.get("/api/f/identity/vault", headers=DEV).json()
    kinds = [x["kind"] for x in v["reminders"]]
    assert kinds.count("expiry") == 2 and "ip_pin" in kinds and "port_out_pin" in kinds and kinds.count("freeze") == 6
    exp = [x for x in v["reminders"] if x["kind"] == "expiry"]
    assert any(x["urgent"] and "expired" in x["text"] for x in exp) and any(not x["urgent"] and soon in x["text"] for x in exp)
    fz = {f["bureau"]: f for f in v["freezes"]}
    assert set(fz) == set(identity.BUREAUS) and fz["equifax"]["freeze_url"].startswith("https://www.equifax.com/")
    assert fz["experian"]["thaw_url"] and fz["innovis"]["phone"]
    ip = next(x for x in v["reminders"] if x["kind"] == "ip_pin")
    assert ip["url"] == identity.IP_PIN_URL
    # January makes the IP PIN urgent
    jan = calendar.timegm((2027, 1, 10, 12, 0, 0))
    assert next(x for x in identity.reminders(store, "moms-phone", jan) if x["kind"] == "ip_pin")["urgent"] is True
    # freezes and the checklist
    assert c.post("/api/f/identity/freezes", json={"bureau": "equifax", "status": "frozen"}, headers=DEV).json()["freeze"]["status"] == "frozen"
    assert c.post("/api/f/identity/freezes", json={"bureau": "nope", "status": "frozen"}, headers=DEV).status_code == 400
    assert c.post("/api/f/identity/freezes", json={"bureau": "equifax", "status": "melted"}, headers=DEV).status_code == 400
    c.post("/api/f/identity/checklist", json={"item": "ip_pin", "done": True}, headers=DEV)
    c.post("/api/f/identity/checklist", json={"item": "port_out_pin", "done": True}, headers=DEV)
    assert c.post("/api/f/identity/checklist", json={"item": "moon", "done": True}, headers=DEV).status_code == 400
    kinds = [x["kind"] for x in c.get("/api/f/identity/vault", headers=DEV).json()["reminders"]]
    assert "ip_pin" not in kinds and "port_out_pin" not in kinds and kinds.count("freeze") == 5
    # last year's IP PIN doesn't count this year; a year-old freeze gets a nudge
    store.x("UPDATE identity_checklist SET done_ts=? WHERE item='ip_pin'", (int(time.time()) - 400 * 86400,))
    store.x("UPDATE identity_freezes SET ts=? WHERE bureau='equifax'", (int(time.time()) - 400 * 86400,))
    kinds = [x["kind"] for x in c.get("/api/f/identity/vault", headers=DEV).json()["reminders"]]
    assert "ip_pin" in kinds and "freeze_age" in kinds


# ====================================================================== 7. score, summary, settings, ledger
def test_score_summary_and_settings(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    s0 = c.get("/api/f/identity/summary", headers=DEV).json()
    assert s0["score"] == 0 and s0["level"] == "needs_work" and len(s0["next_steps"]) == 3 and not s0["enrolled"]
    assert {p["id"] for p in s0["parts"]} == {"stepup", "verify_contact", "freezes", "vault", "port_out_pin", "ip_pin", "exposure", "aliases"}
    assert sum(p["max"] for p in s0["parts"]) == 100
    assert c.get("/api/f/identity/summary", headers=DAD).json()["score"] == 10       # a verifier is checkable by default
    mom = Phone(c, DEV)
    mom.enrol()
    assert c.post("/api/f/identity/settings", json={"let_family_check": True}, headers=DEV).status_code == 403
    st = c.post("/api/f/identity/settings", json={"let_family_check": True, "purchase_fingerprint": True},
                headers=hp(DEV, mom.token("identity_settings"))).json()
    assert st == {"let_family_check": True, "purchase_fingerprint": True, "enrolled": True, "presence": "verified"}
    for b in ("equifax", "experian", "transunion"):
        c.post("/api/f/identity/freezes", json={"bureau": b, "status": "frozen"}, headers=DEV)
    for kind, body in (("ssn", {"last4": "6789"}), ("passport", {"country": "USA", "expires": "2031-05-01"}),
                       ("phone", {"value": "256-555-0142"}), ("email", {"value": "m@mail.test"})):
        c.post("/api/f/identity/vault", json={"kind": kind, **body}, headers=hp(DEV, mom.token("vault_edit")))
    c.post("/api/f/identity/checklist", json={"item": "port_out_pin"}, headers=DEV)
    s = c.get("/api/f/identity/summary", headers=DEV).json()
    assert s["score"] == 20 + 10 + 24 + 15 + 5 and s["level"] == "fair" and s["enrolled"] and s["vault_items"] == 4
    assert s["freezes"] == {"frozen": 3, "of": 6} and s["purchase_fingerprint"] is True
    # My exposure: a scan with an open breach costs points; aliases count once module B's table has one
    store.x("CREATE TABLE IF NOT EXISTS exposure_scans (id INTEGER PRIMARY KEY, member TEXT, ts INTEGER, kind TEXT, result_json TEXT)")
    store.x("CREATE TABLE IF NOT EXISTS exposure_findings (id INTEGER PRIMARY KEY, member TEXT, kind TEXT, status TEXT)")
    store.x("INSERT INTO exposure_scans(member, ts, kind) VALUES('moms-phone', 1, 'full')")
    store.x("INSERT INTO exposure_findings(member, kind, status) VALUES('moms-phone', 'breach', 'open')")
    store.x("CREATE TABLE IF NOT EXISTS shield_aliases (id INTEGER PRIMARY KEY, member TEXT, enabled INTEGER)")
    store.x("INSERT INTO shield_aliases(member, enabled) VALUES('moms-phone', 1)")
    s2 = c.get("/api/f/identity/summary", headers=DEV).json()
    assert s2["score"] == s["score"] + 7 + 5
    # the family page: counts and scores only, no identifiers
    fam = identity.summary(store, "home")
    assert fam["enrolled"] == 1 and {x["label"] for x in fam["scores"]} >= {"Mom"}
    assert "moms-phone" not in json.dumps(fam) and "0142" not in json.dumps(fam)


def test_ledger_is_own_only_and_records_ai_actions(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    identity.record_action(store, "home", "moms-phone", "ai", "create_alias", "for shop.example acct 123456789", "done", True)
    identity.record_action(store, "home", "dads-phone", "human", "freeze_status", "Equifax", "frozen")
    mine = c.get("/api/f/identity/ledger", headers=DEV).json()
    assert [e["actor"] for e in mine["entries"]] == ["ai"] and mine["counts"]["by_ai"] == 1
    assert "123456789" not in json.dumps(mine)
    assert c.get("/api/f/identity/ledger", params={"member": "dads-phone"}, headers=DEV).status_code == 403
    assert len(admin.get("/api/f/identity/ledger").json()["entries"]) == 2
    assert len(admin.get("/api/f/identity/ledger", params={"member": "dads-phone"}).json()["entries"]) == 1
    # the integrator's hook for modules that mount before identity (module B's alias routes)
    assert deps.get("identity_ledger") is None                                        # the harness doesn't inject it; api.py does


def test_transparency_report_carries_identity(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    identity.record_action(store, "home", "moms-phone", "ai", "ai_action", "x", "done", True)
    t = admin.get("/api/f/transparency").json()
    assert t["identity"]["actions"] == 1 and t["identity"]["by_ai"] == 1 and t["identity"]["with_presence"] == 1
    assert any("Identity Shield" in line for line in t["plain"])
    stores = {r["store"] for r in t["retention"]}
    assert {"Fingerprint keys", "Identity vault", "What Guardian did for you (action ledger)"} <= stores


# ====================================================================== 8. assurance identity layer
def test_assurance_identity_layer_for_elder_and_adult(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path, assurance)
    ms = {m["device"]: m for m in assurance.members(store, deps, "home")}
    assert "identity" in ms["moms-phone"]["applicable"] and "identity" in ms["moms-phone"]["missing"]
    assert any("fingerprint confirmation" in g for g in ms["moms-phone"]["gaps"])
    assert "identity" not in assurance.APPLIES["teen"] and "identity" not in assurance.APPLIES["child"]
    mom = Phone(c, DEV)
    mom.enrol()
    ms = {m["device"]: m for m in assurance.members(store, deps, "home")}
    assert "identity" in ms["moms-phone"]["missing"] and any("Identity Shield score" in g for g in ms["moms-phone"]["gaps"])
    c.post("/api/f/identity/settings", json={"let_family_check": True}, headers=hp(DEV, mom.token("identity_settings")))
    for b in ("equifax", "experian", "transunion"):
        c.post("/api/f/identity/freezes", json={"bureau": b, "status": "frozen"}, headers=DEV)
    for kind, body in (("ssn", {"last4": "6789"}), ("passport", {"country": "USA", "expires": "2031-05-01"})):
        c.post("/api/f/identity/vault", json={"kind": kind, **body}, headers=hp(DEV, mom.token("vault_edit")))
    ms = {m["device"]: m for m in assurance.members(store, deps, "home")}
    assert "identity" in ms["moms-phone"]["covered"]


def test_identity_layer_absent_without_the_module(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, docs, assurance)    # docs creates the tables; identity isn't mounted
    store.touch_device("moms-phone", label="Mom")
    m = assurance.members(store, deps, "home")[0]
    assert "identity" not in m["applicable"]


# ====================================================================== 9. purchases: "Confirm with fingerprint"
def test_purchase_l2_approval_needs_fingerprint_only_when_switched_on(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path, budget, purchases)

    n = iter(range(150, 400, 7))

    def l2():
        d = asyncio.run(purchases.evaluate(store, deps, {"member": "moms-phone", "merchant": {"name": "Kroger", "domain": "kroger.com"},
                                                         "amount": next(n), "channel": "web"}))
        assert d["level"] == "confirm"
        return d["request_id"]

    mom = Phone(c, DEV)
    mom.enrol()
    r = c.post(f"/api/f/purchases/{l2()}/decide", json={"decision": "approve"}, headers=DEV)
    assert r.status_code == 200 and "presence" not in r.json()                         # setting off: as before
    c.post("/api/f/identity/settings", json={"purchase_fingerprint": True}, headers=hp(DEV, mom.token("identity_settings")))
    rid = l2()
    r = c.post(f"/api/f/purchases/{rid}/decide", json={"decision": "approve"}, headers=DEV)
    assert r.status_code == 403 and r.json()["detail"]["action"] == "purchase_approve"
    r = c.post(f"/api/f/purchases/{rid}/decide", json={"decision": "approve"}, headers=hp(DEV, mom.token("purchase_approve")))
    assert r.status_code == 200 and r.json()["decision"] == "approved" and r.json()["presence"] == "verified"
    # declining never needs the fingerprint
    assert c.post(f"/api/f/purchases/{l2()}/decide", json={"decision": "decline"}, headers=DEV).status_code == 200
    # setting on but no key on this phone: works and says so
    store.x("UPDATE identity_keys SET revoked=1")
    r = c.post(f"/api/f/purchases/{l2()}/decide", json={"decision": "approve"}, headers=DEV)
    assert r.status_code == 200 and r.json()["presence"] == "not_enrolled"


# ====================================================================== 10. wired into the real app
@pytest.fixture
def real(tmp_path):
    os.environ["GUARDIAN_NODE_NAME"] = f"node-{tmp_path.name}"
    from tests.test_api import client as _c, login
    c, db = _c.__wrapped__(tmp_path)
    login(c)
    owner = c.post("/api/devices/tokens", json={"name": "Mom's phone", "kind": "phone"}).json()
    return c, {"Authorization": f"Bearer {owner['token']}"}, owner["device_id"]


def test_wired_app_circle_role_and_opt_out_profile(real):
    c, owner, owner_id = real
    from guardian.guardian_features.api import AREA_MODULES
    assert AREA_MODULES.index("identity") < AREA_MODULES.index("assurance")
    # the circle role change works as before, then needs a fresh password once web step-up is on
    r = c.post(f"/api/admin/circle/members/{owner_id}/role", json={"role": "verifier"})
    assert r.status_code == 200 and r.json() == {"ok": True, "presence": "not_enrolled"}
    assert c.post("/api/f/identity/web", json={"stepup": True}).json()["stepup"] is True
    assert c.post(f"/api/admin/circle/members/{owner_id}/role", json={"role": "owner"}).status_code == 403
    tok = c.post("/api/f/identity/presence/password", json={"action": "circle_role", "password": "correct horse"}).json()["presence_token"]
    r = c.post(f"/api/admin/circle/members/{owner_id}/role", json={"role": "owner"}, headers={"X-Guardian-Presence": tok})
    assert r.status_code == 200 and r.json()["presence"] == "verified"
    # a phone in the real app: opt-out profile edits and the official directory
    body = {"full_name": "Mary Example", "state": "AL", "city": "Huntsville", "email_for_replies": "mary@mail.test"}
    r = c.post("/api/f/exposure/optout/profile", json=body, headers=owner)
    assert r.status_code == 200 and r.json()["presence"] == "not_enrolled"
    mom = Phone(c, owner)
    mom.enrol()
    assert c.post("/api/f/exposure/optout/profile", json=body, headers=owner).status_code == 403
    r = c.post("/api/f/exposure/optout/profile", json=body, headers=hp(owner, mom.token("optout_profile")))
    assert r.status_code == 200 and r.json()["presence"] == "verified"
    assert c.delete("/api/f/exposure/optout/profile", headers=owner).status_code == 403
    assert c.delete("/api/f/exposure/optout/profile", headers=hp(owner, mom.token("optout_profile"))).json()["ok"] is True
    assert c.get("/api/f/identity/official", params={"q": "ssa"}, headers=owner).json()["matches"][0]["id"] == "ssa"
    led = c.get("/api/f/identity/ledger", headers=owner).json()["entries"]
    assert {e["action"] for e in led} >= {"identity_key", "optout_profile"}
    assert c.get("/api/f/identity/ledger").json()["counts"]["total"] >= 3                # the admin sees the household
