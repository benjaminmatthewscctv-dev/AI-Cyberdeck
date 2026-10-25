"""Part 8B module F — household-only lookups: consent per requester from the subject's own phone (parents for a child,
power of attorney for an elder, nobody for another adult), presence on both sides, the subject told about every
lookup, the ledger for both people, limits and abuse alarms, other households 404, the legacy circle_ok switch.
No network: HTTP goes to the exposure test fakes; fingerprint keys are made locally."""
import base64
import json
import re
from types import SimpleNamespace

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from features_harness import DAD, DEV, KID, build
from guardian.guardian_features import covered, exposure, identity
from guardian.guardian_features.breach import BreachWatch
from test_exposure import SITES, FakeNet, resolver

AUNT = {"Authorization": "Bearer aunts-phone"}
OTHER = {"Authorization": "Bearer other-phone"}
ROLES = {"moms-phone": "owner", "dads-phone": "verifier", "kids-phone": "owner", "aunts-phone": "caregiver",
         "other-phone": "verifier"}
CLOCK = re.compile(r"\d{1,2}:\d\d (am|pm)")


def setup(tmp_path, roles=ROLES, require_key=False):
    net = FakeNet()
    transport = httpx.MockTransport(net.handler)
    extra = {"exposure_env": {}, "exposure_transport": transport, "exposure_resolver": resolver, "exposure_inline": True,
             "exposure_rate": 1000, "exposure_hibp_gap_s": 0, "exposure_wmn_sites": SITES[:2],
             "settings": SimpleNamespace(data_dir=tmp_path, public_host="home.example.net"), "roles_of": lambda h: dict(roles),
             "household_of": lambda d: "away" if d == "other-phone" else "home",
             "covered_require_key": require_key}   # off here: these tests are about consent, limits and alarms
    c, admin, store, sent, deps, res = build(tmp_path, exposure, covered, identity, extra_deps=extra)
    deps["breach"] = BreachWatch(store, api_key="test-key", client=httpx.AsyncClient(transport=transport))
    for dev, label in (("moms-phone", "Mom"), ("dads-phone", "Sam"), ("kids-phone", "Kid"), ("aunts-phone", "Aunt"),
                       ("other-phone", "Neighbour")):
        store.touch_device(dev, label=label)
    identity._pw_attempts.clear()
    return c, admin, store, sent, deps, net


def settle(store):
    """Make everyone an old member with old consents, so only the alarm a test is about can fire."""
    store.x("UPDATE device_meta SET first_seen=first_seen-?", (30 * 86400,))
    store.x("UPDATE covered_consent SET ts=ts-?", (86400,))


class Phone:
    def __init__(self, c, headers):
        self.c, self.h = c, headers
        self.key = ec.generate_private_key(ec.SECP256R1())

    def enrol(self):
        spki = base64.b64encode(self.key.public_key().public_bytes(serialization.Encoding.DER,
                                                                   serialization.PublicFormat.SubjectPublicKeyInfo)).decode()
        assert self.c.post("/api/f/identity/keys", json={"public_key_spki_b64": spki}, headers=self.h).status_code == 200
        return self

    def token(self, action):
        ch = self.c.post("/api/f/identity/challenge", json={"action": action}, headers=self.h).json()
        sig = base64.b64encode(self.key.sign(ch["message"].encode(), ec.ECDSA(hashes.SHA256()))).decode()
        v = self.c.post("/api/f/identity/verify", json={"challenge_id": ch["challenge_id"], "signature_b64": sig}, headers=self.h)
        assert v.status_code == 200, v.text
        return v.json()["presence_token"]

    def hp(self, action):
        return {**self.h, "X-Guardian-Presence": self.token(action)}


def add(c, kind, value, headers=DEV):
    r = c.post("/api/f/exposure/identifiers", json={"kind": kind, "value": value}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["identifier"]


def grant(c, requester, headers=DEV, subject=None, **kw):
    body = {"requester": requester, "allow": True, **({"subject": subject} if subject else {})}
    return c.post("/api/f/covered/consent", json=body, headers=headers, **kw)


def to(sent, device, category=None):
    return [m for d, cat, m, esc in sent if d == device and (category is None or cat == category)]


def ledger(store, member, action="covered_lookup"):
    return store.q("SELECT * FROM identity_actions WHERE member=? AND action=? ORDER BY id", (member, action))


# ====================================================================== the circle: ids from the list, this household only
def test_people_come_from_the_circle_and_other_households_are_404(tmp_path):
    c, admin, store, sent, deps, net = setup(tmp_path)
    p = c.get("/api/f/covered/people", headers=DAD).json()
    ids = {x["member"] for x in p["people"]}
    assert {"moms-phone", "kids-phone", "aunts-phone"} <= ids and "dads-phone" not in ids and "other-phone" not in ids
    assert p["me"] == {"member": "dads-phone", "label": "Sam", "role": "verifier", "minor": False}
    assert p["limits"]["lookups_per_day"] == 3
    mom = next(x for x in p["people"] if x["member"] == "moms-phone")
    assert mom["i_may_check"] is False and mom["i_can_agree_for"] is None
    add(c, "username", "marysmith88")
    grant(c, "dads-phone")
    # no free text: a name is not a subject; another household's phone is not in the circle (both ways)
    assert c.get("/api/f/exposure?member=Mom", headers=DAD).status_code == 404
    assert c.get("/api/f/exposure?member=other-phone", headers=DAD).status_code == 404
    assert c.get("/api/f/exposure?member=moms-phone", headers=OTHER).status_code == 404
    assert c.post("/api/f/exposure/scan", json={"member": "moms-phone"}, headers=OTHER).status_code == 404
    assert grant(c, "other-phone").status_code == 404                                  # can't let an outsider check you
    assert grant(c, "dads-phone", headers=OTHER, subject="moms-phone").status_code == 404
    assert c.get("/api/f/covered/photos?member=moms-phone", headers=OTHER).status_code == 404
    assert c.get("/api/f/exposure?member=moms-phone", headers=DAD).status_code == 200
    assert store.q("SELECT COUNT(*) n FROM covered_lookups WHERE requester='other-phone'")[0]["n"] == 0


# ====================================================================== consent paths
def test_nobody_can_agree_for_another_adult(tmp_path):
    c, admin, store, sent, deps, net = setup(tmp_path)
    add(c, "username", "marysmith88")
    # the verifier, a caregiver without power of attorney, and another owner all fail for adults
    assert grant(c, "dads-phone", headers=DAD, subject="moms-phone").status_code == 403
    assert grant(c, "aunts-phone", headers=AUNT, subject="moms-phone").status_code == 403
    r = grant(c, "moms-phone", headers=DEV, subject="dads-phone")
    assert r.status_code == 403 and "Nobody can agree for another adult" in r.json()["detail"]
    # an adult helper can't be turned into a "child" to get around it
    assert c.post("/api/f/covered/minor", json={"member": "dads-phone", "minor": True}, headers=DEV).status_code == 400
    assert c.post("/api/f/covered/minor", json={"member": "kids-phone", "minor": True}, headers=DAD).status_code == 403
    assert c.get("/api/f/exposure?member=moms-phone", headers=DAD).status_code == 403
    assert store.q("SELECT COUNT(*) n FROM covered_consent")[0]["n"] == 0
    # everyone can always see their own; agreeing to yourself is pointless
    assert grant(c, "moms-phone").status_code == 400
    assert c.get("/api/f/exposure", headers=DEV).status_code == 200


def test_a_parent_agrees_for_a_child_and_the_child_is_told(tmp_path):
    c, admin, store, sent, deps, net = setup(tmp_path)
    mom = Phone(c, DEV).enrol()
    add(c, "username", "kiddo2015", headers=KID)
    # marking a child needs the parent's fingerprint
    r = c.post("/api/f/covered/minor", json={"member": "kids-phone", "minor": True}, headers=DEV)
    assert r.status_code == 403 and r.json()["detail"]["presence"] == "required"
    r = c.post("/api/f/covered/minor", json={"member": "kids-phone", "minor": True}, headers=mom.hp("covered_consent"))
    assert r.status_code == 200 and r.json()["minor"] is True and r.json()["presence"] == "verified"
    assert any("marked you as a child" in m for m in to(sent, "kids-phone", "covered_consent"))
    # the parent agrees (fingerprint) that they may check the child
    assert grant(c, "moms-phone", subject="kids-phone").status_code == 403
    r = grant(c, "moms-phone", subject="kids-phone", headers=mom.hp("covered_consent"))
    assert r.status_code == 200 and r.json()["how"] == "parent"
    assert any("Mom agreed that they may check your exposure" in m for m in to(sent, "kids-phone"))
    view = c.get("/api/f/covered/consent", headers=DEV).json()
    assert view["for_others"][0]["member"] == "kids-phone" and view["for_others"][0]["consents"][0]["how"] == "parent"
    # the lookup: presence from the requester, the child told with the time, the ledger for both
    assert c.get("/api/f/exposure?member=kids-phone", headers=DEV).status_code == 403
    seen = c.get("/api/f/exposure?member=kids-phone", headers=mom.hp("covered_lookup"))
    assert seen.status_code == 200 and seen.json()["identifiers"][0]["label"] == "ki•••"
    note = to(sent, "kids-phone", "covered_lookup")
    assert len(note) == 1 and note[0].startswith("Mom looked at your exposure results, ") and CLOCK.search(note[0])
    assert ledger(store, "kids-phone")[-1]["target"] == "by Mom"
    me = ledger(store, "moms-phone")[-1]
    assert me["target"] == "Kid" and me["presence"] == 1
    # a child can't check anyone, even with a yes
    assert grant(c, "kids-phone", headers=DAD).status_code == 400
    # the child can clear the mark from their own phone: the parent's consent ends with it
    assert c.post("/api/f/covered/minor", json={"minor": False}, headers=KID).json()["minor"] is False
    assert c.get("/api/f/exposure?member=kids-phone", headers=mom.hp("covered_lookup")).status_code == 403


def test_power_of_attorney_lets_a_caregiver_agree_for_an_elder(tmp_path):
    c, admin, store, sent, deps, net = setup(tmp_path)
    mom = Phone(c, DEV).enrol()
    add(c, "username", "marysmith88")
    assert c.post("/api/f/covered/poa", json={"caregiver": "aunts-phone", "on": True}, headers=DEV).status_code == 403
    # only to a caregiver or verifier, never to an owner/child phone
    assert c.post("/api/f/covered/poa", json={"caregiver": "kids-phone", "on": True},
                  headers=mom.hp("covered_consent")).status_code == 400
    r = c.post("/api/f/covered/poa", json={"caregiver": "aunts-phone", "on": True}, headers=mom.hp("covered_consent"))
    assert r.status_code == 200 and r.json()["on"] is True
    assert any("gave you power of attorney" in m for m in to(sent, "aunts-phone"))
    # the caregiver can't hand themselves POA for someone else, and can't agree for Dad (no POA from him)
    assert grant(c, "aunts-phone", headers=AUNT, subject="dads-phone").status_code == 403
    r = grant(c, "aunts-phone", headers=AUNT, subject="moms-phone")
    assert r.status_code == 200 and r.json()["how"] == "poa"
    assert any("Aunt agreed that they may check your exposure" in m for m in to(sent, "moms-phone"))
    assert c.get("/api/f/exposure?member=moms-phone", headers=AUNT).status_code == 200
    assert to(sent, "moms-phone", "covered_lookup")[-1].startswith("Aunt looked at your exposure results")
    # the elder takes POA back: everything agreed under it ends
    assert c.post("/api/f/covered/poa", json={"caregiver": "aunts-phone", "on": False},
                  headers=mom.hp("covered_consent")).json()["on"] is False
    assert c.get("/api/f/exposure?member=moms-phone", headers=AUNT).status_code == 403
    assert c.get("/api/f/covered/consent", headers=DEV).json()["consents"] == []


# ====================================================================== presence, revoke, what a lookup sees
def test_no_consent_403_presence_on_both_sides_and_revoke(tmp_path):
    c, admin, store, sent, deps, net = setup(tmp_path)
    mom, dad = Phone(c, DEV).enrol(), Phone(c, DAD).enrol()
    add(c, "email", "mary.smith@example.com")                         # self-declared: not proven
    add(c, "username", "marysmith88")
    add(c, "name", "Rosalind Ellen Quill")
    add(c, "city_state", "Huntsville, AL")
    r = c.get("/api/f/exposure?member=moms-phone", headers=dad.hp("covered_lookup"))
    assert r.status_code == 403 and "Let my circle check my exposure" in r.json()["detail"]
    # the subject's grant needs her fingerprint
    r = grant(c, "dads-phone")
    assert r.status_code == 403 and r.json()["detail"]["action"] == "covered_consent"
    assert grant(c, "dads-phone", headers=mom.hp("covered_consent")).json()["how"] == "self"
    assert any("You may now run exposure checks for Mom" in m for m in to(sent, "dads-phone"))
    # the requester's lookup needs his
    r = c.get("/api/f/exposure?member=moms-phone", headers=DAD)
    assert r.status_code == 403 and r.json()["detail"]["action"] == "covered_lookup"
    assert c.get("/api/f/exposure?member=moms-phone", headers={**DAD, "X-Guardian-Presence": mom.token("covered_lookup")}).status_code == 403
    seen = c.get("/api/f/exposure?member=moms-phone", headers=dad.hp("covered_lookup")).json()
    assert {i["kind"] for i in seen["identifiers"]} == {"username", "name", "city_state"}         # proven only
    # people-search: link-outs built in the reply, nothing fetched
    b = c.get("/api/f/exposure/brokers?member=moms-phone", headers=dad.hp("covered_lookup"))
    assert b.status_code == 200 and b.headers["cache-control"] == "no-store"
    assert any(x["search_url"] and "Quill" in x["search_url"] for x in b.json()["brokers"])
    assert net.requests == []
    # the scan uses proven identifiers only: the self-declared email never reaches HIBP
    s = c.post("/api/f/exposure/scan", json={"member": "moms-phone"}, headers=dad.hp("covered_lookup"))
    assert s.status_code == 202
    assert not any(r.url.host == "haveibeenpwned.com" for r in net.requests)
    assert c.get(f"/api/f/exposure/scan/{s.json()['scan_id']}", headers=DAD).status_code == 200    # polling: no token
    photos = c.get("/api/f/covered/photos?member=moms-phone", headers=dad.hp("covered_lookup")).json()
    assert photos["own"] is False and {x["id"] for x in photos["links"]} == {"google_lens", "bing_visual", "tineye"}
    texts = to(sent, "moms-phone", "covered_lookup")
    assert [t.split(",")[0] for t in texts] == ["Sam looked at your exposure results", "Sam opened the people-search sites list for you",
                                               "Sam ran an exposure check on you", "Sam opened the photo check (reverse image search) for you"]
    lk = c.get("/api/f/covered/lookups", headers=DEV).json()
    assert [x["what"] for x in lk["of_me"]] == ["photos", "scan", "brokers", "results"] and lk["mine"] == []
    assert c.get("/api/f/covered/lookups", headers=DAD).json()["mine"][0]["text"] == "You opened the photo check for Mom"
    done = lambda m: [r for r in ledger(store, m) if r["status"] == "done"]  # noqa: E731
    assert len(done("moms-phone")) == 4 and len(done("dads-phone")) == 4
    assert all(r["presence"] for r in done("dads-phone"))
    assert [r["status"] for r in ledger(store, "dads-phone") if r["status"] != "done"] == ["refused", "refused"]
    # revoke from her phone, no fingerprint needed; Dad is out straight away (polling too)
    r = c.post("/api/f/covered/consent", json={"requester": "dads-phone", "allow": False}, headers=DEV).json()
    assert r["revoked"] == 1 and r["consents"] == []
    assert c.get("/api/f/exposure?member=moms-phone", headers=dad.hp("covered_lookup")).status_code == 403
    assert c.get(f"/api/f/exposure/scan/{s.json()['scan_id']}", headers=DAD).status_code == 404
    # a requester can't revoke for the subject
    grant(c, "dads-phone", headers=mom.hp("covered_consent"))
    assert c.post("/api/f/covered/consent", json={"subject": "moms-phone", "requester": "dads-phone", "allow": False},
                  headers=DAD).status_code == 403


def test_a_scan_with_nothing_proven_is_refused_and_not_counted(tmp_path):
    c, admin, store, sent, deps, net = setup(tmp_path)
    add(c, "email", "mary.smith@example.com")                           # self-declared only
    grant(c, "dads-phone")
    r = c.post("/api/f/exposure/scan", json={"member": "moms-phone"}, headers=DAD)
    assert r.status_code == 409 and "confirmed" in r.json()["detail"]
    assert store.q("SELECT COUNT(*) n FROM covered_lookups")[0]["n"] == 0 and to(sent, "moms-phone", "covered_lookup") == []
    assert net.requests == []


# ====================================================================== limits and alarms
def test_daily_limit_and_repeat_alarms(tmp_path):
    c, admin, store, sent, deps, net = setup(tmp_path)
    add(c, "username", "marysmith88")
    grant(c, "dads-phone")
    settle(store)
    for i in range(3):
        assert c.get("/api/f/exposure?member=moms-phone", headers=DAD).status_code == 200
        assert c.get("/api/f/exposure/brokers?member=moms-phone", headers=DAD).status_code == 200    # same session
        store.x("UPDATE covered_lookups SET ts=ts-?", (covered.SESSION_S + 1,))                    # next session
    assert to(sent, "moms-phone", "covered_alarm")[0].startswith("Sam has checked your exposure 3 times today")
    r = c.get("/api/f/exposure?member=moms-phone", headers=DAD)
    assert r.status_code == 429 and "3 times today" in r.json()["detail"]
    alarms = [(d, cat, esc) for d, cat, m, esc in sent if cat == "covered_alarm"]
    assert ("moms-phone", "covered_alarm", True) in alarms and ("kids-phone", "covered_alarm", True) in alarms   # owners told
    assert ("dads-phone", "covered_alarm", True) not in alarms
    assert any("tried to check" in m for m in to(sent, "moms-phone", "covered_alarm"))
    assert {r["kind"] for r in store.q("SELECT kind FROM covered_alarms")} == {"repeat", "blocked"}
    assert c.get("/api/f/exposure?member=moms-phone", headers=DAD).status_code == 429             # still blocked, no new alarm
    assert store.q("SELECT COUNT(*) n FROM covered_alarms")[0]["n"] == 2
    # the next day it works again
    store.x("UPDATE covered_lookups SET ts=ts-86400")
    assert c.get("/api/f/exposure?member=moms-phone", headers=DAD).status_code == 200
    s = covered.summary(store, "home")
    assert s["lookups_7d"] == 4 and s["alarms_7d"] == 2 and s["consents"] == 1
    assert all(isinstance(v, int) for v in s.values()) and "phone" not in json.dumps(s)


def test_new_member_and_quick_consent_alarms(tmp_path):
    c, admin, store, sent, deps, net = setup(tmp_path)
    add(c, "username", "marysmith88")
    grant(c, "dads-phone")                                              # fresh phones, consent a moment ago
    assert c.get("/api/f/exposure?member=moms-phone", headers=DAD).status_code == 200
    kinds = {r["kind"] for r in store.q("SELECT kind FROM covered_alarms")}
    assert kinds == {"new_member", "quick_consent"}
    msgs = to(sent, "moms-phone", "covered_alarm")
    assert any("same day you were added" in m for m in msgs) and any("minutes after it was given" in m for m in msgs)
    assert any("Please check in" in m for m in to(sent, "kids-phone", "covered_alarm"))
    assert all(esc for d, cat, m, esc in sent if cat == "covered_alarm")
    assert any(r["status"] == "alarm" for r in ledger(store, "moms-phone"))
    # settled members, an old consent: a lookup is just a lookup
    store.x("DELETE FROM covered_alarms")
    settle(store)
    store.x("UPDATE covered_lookups SET ts=ts-?", (covered.SESSION_S + 1,))
    n = len(sent)
    assert c.get("/api/f/exposure?member=moms-phone", headers=DAD).status_code == 200
    assert [cat for d, cat, m, esc in sent[n:]] == ["covered_lookup"]


# ====================================================================== the legacy switch
def test_legacy_circle_ok_becomes_consent_for_every_verifier(tmp_path):
    # an old database: the Part 7 switch was on
    c0, _, store0, _, _, _ = build(tmp_path, exposure, extra_deps={"settings": SimpleNamespace(data_dir=tmp_path),
                                                                     "roles_of": lambda h: dict(ROLES)})
    store0.x("INSERT INTO exposure_consent(member,circle_ok,ts) VALUES('moms-phone',1,1700000000)")
    store0.x("INSERT INTO exposure_consent(member,circle_ok,ts) VALUES('dads-phone',0,1700000000)")
    c, admin, store, sent, deps, net = setup(tmp_path)                 # the new code mounts on the same database
    rows = store.q("SELECT * FROM covered_consent")
    assert [(r["subject"], r["requester"], r["how"]) for r in rows] == [("moms-phone", "*", "legacy")]
    assert store.q("SELECT circle_ok FROM exposure_consent WHERE member='moms-phone'")[0]["circle_ok"] == 2   # moved once
    add(c, "username", "marysmith88")
    assert c.get("/api/f/exposure/consent", headers=DEV).json() == {"circle_ok": True}
    # the verifier may check; an owner phone and the caregiver may not
    assert c.get("/api/f/exposure?member=moms-phone", headers=DAD).status_code == 200
    assert c.get("/api/f/exposure?member=moms-phone", headers=KID).status_code == 403
    assert c.get("/api/f/exposure?member=moms-phone", headers=AUNT).status_code == 403
    # she is told once that she can narrow it
    notices = to(sent, "moms-phone", "covered_consent")
    assert len(notices) == 1 and "Who may check me" in notices[0]
    c.get("/api/f/covered/people", headers=DEV)
    covered.migrate_legacy(store, deps)
    assert len(to(sent, "moms-phone", "covered_consent")) == 1 and len(store.q("SELECT * FROM covered_consent")) == 1
    view = c.get("/api/f/covered/consent", headers=DEV).json()
    assert view["notice"] and view["consents"][0]["requester"] == "verifiers" and view["consents"][0]["how"] == "legacy"
    # narrowing: off for every verifier, on for Sam only
    c.post("/api/f/covered/consent", json={"requester": "verifiers", "allow": False}, headers=DEV)
    assert c.get("/api/f/covered/consent", headers=DEV).json()["notice"] is None
    assert c.get("/api/f/exposure/consent", headers=DEV).json() == {"circle_ok": False}
    assert grant(c, "dads-phone").status_code == 200
    assert [x["requester"] for x in c.get("/api/f/covered/consent", headers=DEV).json()["consents"]] == ["dads-phone"]
    # the old switch keeps working: off = nobody
    assert c.post("/api/f/exposure/consent", json={"circle_ok": False}, headers=DEV).json()["circle_ok"] is False
    assert c.get("/api/f/exposure?member=moms-phone", headers=DAD).status_code == 403
    # and with a fingerprint key, switching it on needs the token
    mom = Phone(c, DEV).enrol()
    assert c.post("/api/f/exposure/consent", json={"circle_ok": True}, headers=DEV).status_code == 403
    assert c.post("/api/f/exposure/consent", json={"circle_ok": True}, headers=mom.hp("covered_consent")).json()["circle_ok"] is True


def test_presence_actions_and_area_module_order():
    from guardian.guardian_features import api as fapi
    assert "covered_consent" in identity.ACTIONS and "covered_lookup" in identity.ACTIONS
    mods = list(fapi.AREA_MODULES)
    assert mods.index("exposure") < mods.index("covered") < mods.index("assurance")


def test_checking_someone_else_always_needs_a_fingerprint_key(tmp_path):
    c, admin, store, sent, deps, net = setup(tmp_path, require_key=True)
    add(c, "username", "mom_user_1952")
    assert grant(c, "dads-phone").status_code == 200
    r = c.get("/api/f/exposure?member=moms-phone", headers=DAD)          # Dad's phone has no key
    assert r.status_code == 403 and r.json()["detail"]["enrol"] is True
    dad = Phone(c, DAD).enrol()
    assert c.get("/api/f/exposure?member=moms-phone", headers=DAD).status_code == 403          # key, but no token
    assert c.get("/api/f/exposure?member=moms-phone", headers=dad.hp("covered_lookup")).status_code == 200
    assert c.get("/api/f/exposure", headers=DEV).status_code == 200      # your own view never needs it
