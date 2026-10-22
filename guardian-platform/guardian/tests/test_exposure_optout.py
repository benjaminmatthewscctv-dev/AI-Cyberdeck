"""Part 7B: "Opt me out" — removal requests for a member's OWN data. Letters per state (a law is named only where it
applies), mailto drafts, the plan, status / due / follow-up, the mailbox confirmation catcher, and the guardrails:
own phone only, details encrypted, nothing sent anywhere by the server. No network: every HTTP call is a fake."""
import asyncio
import json
import re
import time
from types import SimpleNamespace
from urllib.parse import unquote, urlparse

import httpx
import pytest

from features_harness import DAD, DEV, build
from guardian.guardian_features import exposure, mailbox

FULL, CITY, EMAIL = "Rosalind Ellen Quill", "Huntsville", "rosalind.quill@example.com"
PROFILE = {"full_name": FULL, "state": "VA", "city": CITY, "email_for_replies": EMAIL}
THREATS = re.compile(r"\b(sue|lawsuit|legal action|attorney|court|penalt|fine[sd]?\b|damages|or else|demand)", re.I)
MAIL_ENV = {"GMAIL_CLIENT_ID": "gid", "GMAIL_CLIENT_SECRET": "gsecret"}


class FakeNet:
    """Every request any module makes; plus a tiny Gmail for the confirmation catcher."""

    def __init__(self, address=EMAIL):
        self.requests: list[httpx.Request] = []
        self.address = address
        self.broker_mail: list[dict] = []

    def seen(self) -> str:
        return "\n".join(f"{r.method} {unquote(str(r.url))} {dict(r.headers)} {r.content.decode(errors='replace')}" for r in self.requests)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        u = request.url
        if u.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "acc-1", "expires_in": 3600})
        if u.host == "gmail.googleapis.com" and u.path == "/gmail/v1/users/me/profile":
            return httpx.Response(200, json={"emailAddress": self.address})
        if u.host == "gmail.googleapis.com" and u.path == "/gmail/v1/users/me/messages":
            q = u.params["q"]
            if "from:(" in q:                                 # the opt-out watcher's own narrow look
                return httpx.Response(200, json={"messages": [{"id": m["id"]} for m in self.broker_mail]})
            return httpx.Response(200, json={"messages": []})
        if u.host == "gmail.googleapis.com" and u.path.startswith("/gmail/v1/users/me/messages/"):
            m = next(x for x in self.broker_mail if x["id"] == u.path.rsplit("/", 1)[1])
            return httpx.Response(200, json={"id": m["id"], "snippet": m["snippet"], "internalDate": str(int(time.time()) * 1000),
                                             "payload": {"headers": [{"name": "From", "value": m["from"]},
                                                                     {"name": "Subject", "value": m["subject"]}]}})
        return httpx.Response(404)


def setup(tmp_path, with_mailbox=False, address=EMAIL):
    net = FakeNet(address)
    transport = httpx.MockTransport(net.handler)
    smtp = []
    extra = {"exposure_env": {}, "exposure_transport": transport, "exposure_resolver": lambda h: ["93.184.216.34"],
             "exposure_inline": True, "exposure_wmn_sites": [], "exposure_smtp_send": lambda *a: smtp.append(a),
             "settings": SimpleNamespace(data_dir=tmp_path, public_host="home.example.net"), "roles_of": lambda h: {}}
    mods = (exposure,)
    if with_mailbox:
        extra.update(mail_env=MAIL_ENV, mail_transport=transport)
        mods = (mailbox, exposure)
    c, admin, store, sent, deps, results = build(tmp_path, *mods, extra_deps=extra)
    ex = results[-1]
    mb = results[0] if with_mailbox else None
    if mb:
        f, now = mb.fernet(), int(time.time())
        store.x("INSERT INTO mail_accounts(device,household,provider,enc_refresh,enc_access,access_expires,connected_ts) "
                "VALUES(?,?,?,?,?,?,?)", ("moms-phone", "home", "gmail", f.encrypt(b"ref-1"), f.encrypt(b"acc-1"), now + 3600, now))
    return SimpleNamespace(c=c, admin=admin, store=store, sent=sent, deps=deps, ex=ex, mb=mb, net=net, smtp=smtp)


def profile(t, body=PROFILE, headers=DEV):
    r = t.c.post("/api/f/exposure/optout/profile", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def plan(t, headers=DEV, **body):
    r = t.c.post("/api/f/exposure/optout/plan", json=body, headers=headers)
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    return r.json()


def broker(e_id="spokeo"):
    return next(e for e in exposure.builtin()["entries"] if e["id"] == e_id)


PROF = {"full_name": FULL, "state": "VA", "city": CITY, "email": EMAIL}


# ====================================================================== the state law table
def test_state_law_table_is_verified_and_sourced():
    laws = exposure.state_laws()
    st = laws["states"]
    assert sorted(st) == sorted(["CA", "VA", "CO", "CT", "UT", "TX", "OR", "MT", "IA", "DE", "NH", "NJ", "TN", "MN", "MD",
                                 "IN", "KY", "RI", "NE"])
    for code, row in st.items():
        assert row["state"] == exposure.STATES[code]
        assert row["law_name"] and row["citation"] and re.match(r"^\d{4}-\d{2}-\d{2}$", row["effective"])
        assert row["response_days"] == (90 if code == "IA" else 45), code
        assert row["deletion_scope"] in ("all", "provided_by_consumer") and row["opt_out_sale"] is True
        host = urlparse(row["source_url"]).hostname
        assert row["source_url"].startswith("https://") and (host.endswith(".gov") or host.endswith(".us") or ".state." in host
                                                             or host in ("law.lis.virginia.gov", "coag.gov", "www.revisor.mn.gov",
                                                                         "nebraskalegislature.gov", "webserver.rilegislature.gov",
                                                                         "www.oregonlegislature.gov", "archive.legmt.gov",
                                                                         "apps.legislature.ky.gov", "iga.in.gov",
                                                                         "publications.tnsosfiles.com", "capitol.texas.gov",
                                                                         "le.utah.gov", "delcode.delaware.gov", "gc.nh.gov",
                                                                         "pub.njleg.state.nj.us", "mgaleg.maryland.gov",
                                                                         "leginfo.legislature.ca.gov", "www.legis.iowa.gov",
                                                                         "www.cga.ct.gov")), row["source_url"]
        assert row["source_note"] and row["checked"]
    assert {c for c, r in st.items() if r["deletion_scope"] == "provided_by_consumer"} == {"CA", "UT", "IA"}
    assert st["CA"]["opt_out_sale_days"] == 15 and "cppa.ca.gov" in st["CA"]["opt_out_sale_source"]
    drop = laws["california_drop"]
    assert drop["url"].startswith("https://consumer.drop.privacy.ca.gov") and "cppa.ca.gov" in drop["source_url"]
    assert exposure.deadline_days("IA") == 90 and exposure.deadline_days("VA") == 45
    assert exposure.deadline_days("AL") == exposure.DEFAULT_DEADLINE_DAYS == 45 and exposure.law_for("AL") is None


# ====================================================================== letters
def test_letters_name_a_law_only_where_it_applies():
    sp = broker("spokeo")
    va = exposure.removal_letter(sp, PROF, [], exposure.law_for("VA"))
    assert va["subject"] == "Request to delete my personal information and opt out of its sale or sharing"
    assert va["to"] == sp["privacy_email"]
    b = va["body"]
    assert "Virginia Consumer Data Protection Act (Va. Code § 59.1-575 et seq.)" in b and "within 45 days" in b
    assert "to the extent it applies to your business" in b
    for must in (FULL, CITY, "Virginia", EMAIL, "Delete all personal information", "Stop selling or sharing",
                 "Confirm in writing", "Spokeo"):
        assert must in b, must
    assert not THREATS.search(b)

    ia = exposure.removal_letter(sp, {**PROF, "state": "IA"}, [], exposure.law_for("IA"))["body"]
    assert "Iowa" in ia and "within 90 days" in ia and "delete any other information about me voluntarily" in ia
    ca = exposure.removal_letter(sp, {**PROF, "state": "CA"}, [], exposure.law_for("CA"))["body"]
    assert "California Consumer Privacy Act" in ca and "15 business days" in ca and "within 45 days" in ca

    al = exposure.removal_letter(sp, {**PROF, "state": "AL"}, [], None)["body"]
    assert "does not have a general consumer privacy law" in al and sp["privacy_email_source"] in al
    for row in exposure.state_laws()["states"].values():                   # no law is claimed for Alabama
        assert row["law_name"] not in al and row["short"] not in al.split()
    assert "Act" not in al and not THREATS.search(al)

    listed = exposure.removal_letter(sp, PROF, ["https://www.spokeo.com/Rosalind-Quill/Virginia/x"], None)["body"]
    assert "https://www.spokeo.com/Rosalind-Quill/Virginia/x" in listed and "Please search for my name" not in listed

    fu = exposure.followup_letter(sp, PROF, [], exposure.law_for("VA"), int(time.mktime((2026, 9, 1, 12, 0, 0, 0, 0, -1))))
    assert fu["subject"].startswith("Follow-up: request to delete") and "September 1, 2026" in fu["subject"]
    assert "September 1, 2026" in fu["body"] and "45 days, and that time has now passed" in fu["body"]
    assert not THREATS.search(fu["body"])
    fu_al = exposure.followup_letter(sp, {**PROF, "state": "AL"}, [], None, int(time.time()))["body"]
    assert "Act" not in fu_al and "has now passed" not in fu_al


def test_mailto_is_encoded_and_long_letters_split_into_drafts():
    sp = broker("spokeo")
    letter = exposure.removal_letter(sp, PROF, [], exposure.law_for("VA"))
    one = exposure.mailto_drafts(letter["to"], letter["subject"], letter["body"])
    assert len(one) == 1
    u = one[0]["mailto"]
    assert u.startswith(f"mailto:{sp['privacy_email']}?subject=Request%20to%20delete") and "&body=" in u
    assert " " not in u and "\n" not in u and "%0D%0A" in u                                # RFC 6068: CRLF, percent-encoded
    assert unquote(u.split("&body=", 1)[1]) == letter["body"].replace("\n", "\r\n")
    assert len(u) <= exposure.MAILTO_MAX
    many = [f"https://www.spokeo.com/Rosalind-Quill/Virginia/Huntsville/p{i:03d}-{'x' * 40}" for i in range(40)]
    long = exposure.removal_letter(sp, PROF, many, exposure.law_for("VA"))
    drafts = exposure.mailto_drafts(long["to"], long["subject"], long["body"])
    assert len(drafts) >= 2
    n = len(drafts)
    for i, d in enumerate(drafts, 1):
        assert len(d["mailto"]) <= exposure.MAILTO_MAX and d["subject"].endswith(f"(part {i} of {n})")
        assert unquote(d["mailto"].split("&body=", 1)[1]) == d["body"].replace("\n", "\r\n")
    joined = "\n".join(d["body"] for d in drafts)
    assert all(x in joined for x in many) and FULL in joined
    # one enormous unbreakable token is still cut to fit
    huge = exposure.mailto_drafts("a@b.example", "s", "y" * 5000)
    assert len(huge) > 2 and all(len(d["mailto"]) <= exposure.MAILTO_MAX for d in huge)
    assert "".join(d["body"].removeprefix("(continued)\n\n") for d in huge) == "y" * 5000


# ====================================================================== the member's details
def test_profile_is_own_encrypted_masked_and_reuses_identifiers(tmp_path):
    t = setup(tmp_path)
    empty = t.c.get("/api/f/exposure/optout/profile", headers=DEV).json()
    assert empty["set"] is False and set(empty["missing"]) == {"full_name", "state", "email_for_replies"}
    for kind, value in (("name", FULL), ("city_state", "Huntsville, AL"), ("email", EMAIL)):
        assert t.c.post("/api/f/exposure/identifiers", json={"kind": kind, "value": value}, headers=DEV).status_code == 200
    g = t.c.get("/api/f/exposure/optout/profile", headers=DEV)
    assert g.headers["cache-control"] == "no-store"
    p = g.json()
    assert p["set"] is True and p["saved"] is False and p["profile"]["state"] == "AL"         # from the identifiers
    assert p["profile"]["full_name"] == "R••• Q•••" and p["profile"]["email_for_replies"] == "r•••@example.com"
    assert p["profile"]["city"] == "H•••" and p["law"] is None and p["deadline_days"] == 45
    out = profile(t, {"state": "Virginia"})                                                      # any subset
    assert out["profile"]["state"] == "VA" and out["law"]["short"] == "VCDPA" and out["set"] is True
    assert t.ex.optout_profile_plain("moms-phone")["city"] is None           # a town from another state is not reused
    out = profile(t, {"full_name": "", "city": "Norfolk", "email_for_replies": "  "})            # blank keeps the stored value
    plain = t.ex.optout_profile_plain("moms-phone")
    assert plain == {"full_name": FULL, "state": "VA", "city": "Norfolk", "email": EMAIL}
    text = json.dumps(out)
    assert FULL not in text and EMAIL not in text and "Norfolk" not in text
    raw = b"".join(bytes(v) for r in t.store.q("SELECT * FROM exposure_optout_profile") for v in dict(r).values() if isinstance(v, bytes))
    for secret in (b"Rosalind", b"Norfolk", b"rosalind.quill", b"VA"):
        assert secret not in raw
    for bad in ({"state": "Narnia"}, {"email_for_replies": "nope"}, {"full_name": "R2D2"}, {"city": "12345"}):
        assert t.c.post("/api/f/exposure/optout/profile", json=bad, headers=DEV).status_code == 400, bad
    assert t.c.post("/api/f/exposure/optout/profile", json={**PROFILE, "member": "dads-phone"}, headers=DEV).status_code == 403
    assert t.c.get("/api/f/exposure/optout/profile?member=moms-phone", headers=DAD).status_code == 403
    assert t.c.get("/api/f/exposure/optout/profile", headers=DAD).json()["set"] is False           # dad sees only his own
    assert t.c.get("/api/f/exposure/optout/profile").status_code == 401
    assert t.admin.get("/api/f/exposure/optout/profile").status_code == 401                       # not even the admin
    assert t.c.delete("/api/f/exposure/optout/profile", headers=DEV).json()["ok"] is True
    assert not t.store.q("SELECT 1 FROM exposure_optout_profile")


# ====================================================================== the plan
def test_plan_shape_methods_checklists_and_nationwide(tmp_path):
    t = setup(tmp_path)
    before = plan(t)
    assert before["ready"] is False and before["brokers"] and all("body" not in b for b in before["brokers"])
    profile(t)
    assert t.c.post("/api/f/exposure/brokers/thatsthem", json={"status": "found", "listing_url": "https://thatsthem.com/name/Rosalind-Quill/x"},
                    headers=DEV).status_code == 200
    p = plan(t)
    assert p["ready"] is True and p["state"] == "VA" and p["law"]["short"] == "VCDPA" and p["deadline_days"] == 45
    assert {"brokers", "nationwide", "confirmations", "progress", "notes"} <= p.keys()
    cat = {e["id"]: e for e in exposure.builtin()["entries"] if e["kind"] == "broker"}
    assert {b["id"] for b in p["brokers"]} == set(cat)
    for b in p["brokers"]:
        e = cat[b["id"]]
        want = "both" if e.get("privacy_email") and e.get("optout_url") else "email" if e.get("privacy_email") else "form"
        assert b["method"] == want, b["id"]
        assert {"id", "name", "method", "requires", "status", "due", "overdue", "followup", "typical_days"} <= b.keys()
        assert b["status"] == "" and b["due"] is None and set(b["requires"]) <= set(exposure.REQUIRES)
        if b["method"] in ("email", "both"):
            assert b["to"] == e["privacy_email"] and b["subject"] == exposure.LETTER_SUBJECT and FULL in b["body"]
            assert isinstance(b["mailto"], str) and b["mailto"].startswith("mailto:") and len(b["drafts"]) == 1
            assert "Virginia Consumer Data Protection Act" in b["body"]
        if b["method"] in ("form", "both"):
            assert b["form_url"] == e["optout_url"] and isinstance(b["checklist"], list)
            kinds = [i["kind"] for i in b["checklist"]]
            assert kinds[0] == "open" and kinds[-1] == "done" and {"label", "value", "kind"} <= b["checklist"][1].keys()
            for req in b["requires"]:
                assert req in kinds
    tt = next(b for b in p["brokers"] if b["id"] == "thatsthem")
    assert tt["method"] == "form" and "to" not in tt and tt["listed"] == "found" and tt["listings"] == 1
    items = [i for i in tt["checklist"] if i["value"]]
    assert items[0] == {"label": "Paste the link to your listing", "value": "https://thatsthem.com/name/Rosalind-Quill/x", "kind": "listing_url"}
    assert [i["kind"] for i in items[1:]] == ["name", "city", "state", "email"] and items[3]["value"] == "Virginia"
    assert any(i["kind"] == "phone" and i["value"] == "" for i in tt["checklist"])       # Guardian has no phone to copy
    ids = {n["id"] for n in p["nationwide"]}
    assert "optout_ca_drop" not in ids and {"optout_prescreen", "optout_dmachoice", "optout_daa"} <= ids
    assert p["progress"]["total"] == len(p["brokers"]) and p["progress"]["removed"] == 0
    profile(t, {"state": "CA"})
    ca = plan(t)
    drop = next(n for n in ca["nationwide"] if n["id"] == "optout_ca_drop")
    assert drop["states"] == ["CA"] and drop["url"].startswith("https://consumer.drop.privacy.ca.gov")
    assert "California Consumer Privacy Act" in next(b for b in ca["brokers"] if b["method"] != "form")["body"]
    only = plan(t, brokers=["spokeo"])
    assert [b["id"] for b in only["brokers"]] == ["spokeo"]
    # a listing on another site is refused, and the listing itself is encrypted
    bad = t.c.post("/api/f/exposure/brokers/spokeo", json={"status": "found", "listing_url": "https://evil.example/spokeo.com"}, headers=DEV)
    assert bad.status_code == 400
    raw = b"".join(bytes(r["urls_enc"]) for r in t.store.q("SELECT urls_enc FROM exposure_listings"))
    assert b"Rosalind" not in raw and b"thatsthem" not in raw
    # nobody else's plan: the body cannot name another member, and dad's own plan holds nothing of mom's
    assert t.c.post("/api/f/exposure/optout/plan", json={"member": "moms-phone"}, headers=DAD).status_code == 403
    dad = plan(t, headers=DAD)
    assert dad["ready"] is False and FULL not in json.dumps(dad) and EMAIL not in json.dumps(dad)
    assert t.c.post("/api/f/exposure/optout/plan", json={}).status_code == 401


# ====================================================================== status, due dates, follow-ups
def test_status_due_followup_and_counts(tmp_path):
    t = setup(tmp_path)
    profile(t)
    r = t.c.get("/api/f/exposure/optout/followup/spokeo", headers=DEV)
    assert r.status_code == 409 and "Nothing has been sent" in r.json()["detail"]
    nf = t.c.get("/api/f/exposure/optout/followup/nosuchsite", headers=DEV)
    assert nf.status_code == 404 and nf.json()["detail"] == "That site is not on the opt-out list."
    assert t.c.post("/api/f/exposure/optout/nosuchsite/status", json={"status": "sent"}, headers=DEV).status_code == 404
    assert t.c.post("/api/f/exposure/optout/spokeo/status", json={"status": "maybe"}, headers=DEV).status_code == 400
    assert t.c.post("/api/f/exposure/optout/spokeo/status", json={"status": "sent", "member": "dads-phone"}, headers=DEV).status_code == 403
    now = int(time.time())
    s = t.c.post("/api/f/exposure/optout/spokeo/status", json={"status": "sent"}, headers=DEV).json()
    assert s["ok"] and abs(s["due"] - (now + 45 * exposure.DAY)) < 5 and "45 days" in s["message"]
    t.c.post("/api/f/exposure/optout/thatsthem/status", json={"status": "sent"}, headers=DEV)        # a form: no follow-up letter
    sp = next(b for b in plan(t)["brokers"] if b["id"] == "spokeo")
    assert sp["status"] == "sent" and sp["overdue"] is False and sp["followup"] is False and sp["days_left"] in (44, 45)
    # the people-search checklist follows along
    assert {x["id"]: x["status"] for x in t.c.get("/api/f/exposure/brokers", headers=DEV).json()["brokers"]}["spokeo"] == "requested"
    early = t.c.get("/api/f/exposure/optout/followup/spokeo", headers=DEV).json()
    assert early["overdue"] is False and early["to"] == broker()["privacy_email"]
    assert t.c.get("/api/f/exposure/optout/followup/thatsthem", headers=DEV).status_code == 409
    # the deadline passes with no reply: the member is told once, and the follow-up appears
    assert asyncio.run(t.ex.optout_overdue(now + 30 * exposure.DAY)) == 0 and t.sent == []
    assert asyncio.run(t.ex.tick(now + 46 * exposure.DAY))["optout_overdue"] == 2
    assert len(t.sent) == 1 and t.sent[0][:2] == ("moms-phone", "exposure_optout") and t.sent[0][3] is False
    assert "Spokeo" in t.sent[0][2] and "follow-up letter is ready" in t.sent[0][2]
    assert asyncio.run(t.ex.optout_overdue(now + 47 * exposure.DAY)) == 0 and len(t.sent) == 1           # told once
    t.store.x("UPDATE exposure_optout SET due=? WHERE member='moms-phone'", (now - 10,))
    p = plan(t)
    sp = next(b for b in p["brokers"] if b["id"] == "spokeo")
    assert sp["overdue"] is True and sp["followup"] is True and p["progress"]["overdue"] == 2
    fu = t.c.get("/api/f/exposure/optout/followup/spokeo", headers=DEV)
    assert fu.status_code == 200 and fu.headers["cache-control"] == "no-store"
    f = fu.json()
    assert {"to", "subject", "body", "mailto"} <= f.keys() and f["subject"].startswith("Follow-up:") and f["overdue"] is True
    assert "Virginia Consumer Data Protection Act asks a business to respond within 45 days" in f["body"]
    assert f["mailto"].startswith("mailto:") and FULL in f["body"]
    # sending the follow-up restarts the clock
    again = t.c.post("/api/f/exposure/optout/spokeo/status", json={"status": "sent"}, headers=DEV).json()
    assert again["due"] > int(time.time()) + 44 * exposure.DAY
    assert t.store.q("SELECT sends, told FROM exposure_optout WHERE broker='spokeo'")[0]["sends"] == 2
    # Iowa gives 90 days
    profile(t, {"state": "IA"})
    ia = t.c.post("/api/f/exposure/optout/beenverified/status", json={"status": "sent"}, headers=DEV).json()
    assert ia["due"] > int(time.time()) + 89 * exposure.DAY
    for bid, st in (("spokeo", "confirmed"), ("beenverified", "gone"), ("thatsthem", "refused")):
        assert t.c.post(f"/api/f/exposure/optout/{bid}/status", json={"status": st}, headers=DEV).json()["status"] == st
    t.c.post("/api/f/exposure/optout/infotracer/status", json={"status": "no_reply"}, headers=DEV)
    p = plan(t)
    assert p["progress"]["removed"] == 2 and p["progress"]["refused"] == 1
    assert next(b for b in p["brokers"] if b["id"] == "infotracer")["followup"] is True
    counts = exposure.summary(t.store, "home")["optout"]
    assert counts == {"sent": 4, "confirmed": 1, "overdue": 1, "gone": 1, "refused": 1, "waiting": 1}
    blob = json.dumps(exposure.summary(t.store, "home"))
    assert "Spokeo" not in blob and "Rosalind" not in blob and "@" not in blob
    # letters are never stored anywhere
    dump = json.dumps([dict(r) for tbl in ("exposure_optout", "exposure_findings", "exposure_optout_confirm")
                       for r in t.store.q(f"SELECT * FROM {tbl}")], default=str)
    assert "Request to delete" not in dump and "Rosalind" not in dump and "mailto" not in dump


# ====================================================================== the confirmation catcher
def test_mailbox_catches_a_broker_confirmation_email(tmp_path):
    t = setup(tmp_path, with_mailbox=True)
    profile(t)
    assert t.mb.watchers and t.mb.watchers[0].name == "optout"
    asyncio.run(t.mb.run_once())                                                       # nothing waiting: no extra look
    assert not any("from:(" in r.url.params.get("q", "") for r in t.net.requests)
    t.c.post("/api/f/exposure/optout/spokeo/status", json={"status": "sent"}, headers=DEV)
    t.net.broker_mail = [
        {"id": "b1", "from": "Spokeo <noreply@mail.spokeo.com>", "subject": "Please confirm your opt-out request",
         "snippet": "Click the link below to complete your removal from Spokeo."},
        {"id": "b2", "from": "Spokeo <deals@spokeo.com>", "subject": "Save 50% today", "snippet": "A special offer for you"},
        {"id": "b3", "from": "Fake <x@spokeo.com.evil.example>", "subject": "Confirm your opt-out", "snippet": "Click to confirm"},
    ]
    asyncio.run(t.mb.run_once())
    q = next(r.url.params["q"] for r in t.net.requests if "from:(" in r.url.params.get("q", ""))
    assert q.startswith("newer_than:1d from:(") and "spokeo.com" in q and "Rosalind" not in q
    p = plan(t)
    assert p["confirmations"] and p["confirmations"][0]["broker"] == "spokeo" and p["confirmations"][0]["title"] == "Confirm your Spokeo removal"
    sp = next(b for b in p["brokers"] if b["id"] == "spokeo")
    assert sp["status"] == "awaiting_confirmation" and sp["confirm_url"].startswith("https://mail.google.com/mail/u/0/#search/")
    assert len(t.sent) == 1 and "Spokeo sent you an email to confirm" in t.sent[0][2]
    rows = [dict(r) for r in t.store.q("SELECT * FROM exposure_optout_confirm")]
    assert len(rows) == 1 and set(rows[0]) == {"member", "broker", "ts"}                 # only broker id + time
    everything = json.dumps([dict(r) for tbl in ("exposure_optout_confirm", "exposure_optout", "mail_events", "mail_seen")
                             for r in t.store.q(f"SELECT * FROM {tbl}")], default=str)
    assert "opt-out request" not in everything and "noreply" not in everything and "Click" not in everything
    asyncio.run(t.mb.run_once())                                                       # the same mail is handed over once
    assert len(t.sent) == 1
    t.c.post("/api/f/exposure/optout/spokeo/status", json={"status": "confirmed"}, headers=DEV)
    assert plan(t)["confirmations"] == []


def test_catcher_needs_the_mailbox_to_be_the_reply_address(tmp_path):
    t = setup(tmp_path, with_mailbox=True, address="someone.else@example.com")
    profile(t)
    t.c.post("/api/f/exposure/optout/spokeo/status", json={"status": "sent"}, headers=DEV)
    t.net.broker_mail = [{"id": "b1", "from": "noreply@spokeo.com", "subject": "Confirm your opt-out request", "snippet": "confirm"}]
    asyncio.run(t.mb.run_once())
    assert plan(t)["confirmations"] == [] and t.sent == []
    assert t.store.q("SELECT status FROM exposure_optout")[0]["status"] == "sent"


def test_confirm_wording_rules():
    rx = exposure.CONFIRM_RX
    for yes in ("Please confirm your opt-out request", "Verify your removal request", "Click here to complete your suppression",
                "Your opt out: please confirm", "Action needed: confirm your privacy request"):
        assert rx.search(yes), yes
    for no in ("Save 50% today", "Your receipt", "Confirm your order", "New people found near you"):
        assert not rx.search(no), no


# ====================================================================== the guardrail: nothing leaves the house
def test_name_town_and_email_are_never_sent_anywhere_by_the_server(tmp_path):
    t = setup(tmp_path, with_mailbox=True)
    t.c.post("/api/f/exposure/identifiers", json={"kind": "name", "value": FULL}, headers=DEV)
    profile(t)
    t.c.post("/api/f/exposure/brokers/spokeo", json={"status": "found", "listing_url": "https://www.spokeo.com/Rosalind-Quill/p1"}, headers=DEV)
    plan(t)
    for bid in ("spokeo", "beenverified", "whitepages"):
        t.c.post(f"/api/f/exposure/optout/{bid}/status", json={"status": "sent"}, headers=DEV)
    t.c.get("/api/f/exposure/optout/followup/spokeo", headers=DEV)
    t.net.broker_mail = [{"id": "b1", "from": "noreply@spokeo.com", "subject": "Confirm your opt-out request", "snippet": "confirm"}]
    asyncio.run(t.mb.run_once())
    asyncio.run(t.ex.tick(int(time.time()) + 50 * exposure.DAY))
    seen = t.net.seen()
    for secret in ("Rosalind", "Quill", "Huntsville", "rosalind.quill", "Request to delete"):
        assert secret.lower() not in seen.lower(), secret
    assert {r.url.host for r in t.net.requests} <= {"gmail.googleapis.com", "oauth2.googleapis.com"}   # only the mailbox's own reads
    assert all(r.method == "GET" or r.url.host == "oauth2.googleapis.com" for r in t.net.requests)
    assert t.smtp == []                                                                     # Guardian never sends mail for the member


# ====================================================================== the catalog's Part 7B fields
def test_catalog_optout_fields_are_valid_and_sourced():
    cat = exposure.builtin()
    brokers = [e for e in cat["entries"] if e["kind"] == "broker"]
    with_email = [e for e in brokers if e.get("privacy_email")]
    assert len(with_email) >= 8
    for e in brokers:
        assert set(e["form_fields"]) <= set(exposure.FORM_FIELDS) and set(e["requires"]) <= set(exposure.REQUIRES)
        assert isinstance(e["typical_days"], int) and 0 <= e["typical_days"] <= 120
        exposure.validate_optout_fields(e, e)                                              # the same rules as owner additions
        if e.get("privacy_email"):
            assert exposure.EMAIL_RE.match(e["privacy_email"]) and e["privacy_email_source"].startswith("https://")
            assert e["privacy_email"].rsplit("@", 1)[1] in exposure.broker_domains(e)
            assert e["privacy_email_checked"] and e["privacy_email_how"]
        else:
            assert e.get("privacy_email_note")                                             # says why it is empty
    assert {e["id"] for e in with_email} >= {"spokeo", "beenverified", "peopleconnect", "infotracer"}
    opt = {e["id"]: e for e in cat["entries"] if e["kind"] == "optout"}
    assert {"optout_ca_drop", "optout_prescreen", "optout_dmachoice", "optout_nai", "optout_daa", "optout_google_ads"} <= set(opt)
    drop = opt["optout_ca_drop"]
    assert drop["only_state"] == "CA" and urlparse(drop["url"]).hostname == "consumer.drop.privacy.ca.gov"
    assert "cppa.ca.gov" in drop["source"] and "cppa.ca.gov" in drop["verified_on"]
    assert not any(e.get("only_state") for k, e in opt.items() if k != "optout_ca_drop")


def test_owner_entries_take_the_optout_fields(tmp_path):
    t = setup(tmp_path)
    good = {"id": "newbroker", "name": "New Broker", "kind": "broker", "url": "https://newbroker.example/",
            "optout_url": "https://newbroker.example/optout", "steps": ["Open the opt-out page."], "source": "https://newbroker.example/",
            "privacy_email": "privacy@newbroker.example", "privacy_email_source": "https://newbroker.example/privacy",
            "form_fields": ["email", "name"], "requires": ["email_confirm", "captcha"], "typical_days": 5}
    r = t.admin.post("/api/admin/exposure/catalog", json=good)
    assert r.status_code == 200, r.text
    e = r.json()["entry"]
    assert e["requires"] == ["captcha", "email_confirm"] and e["form_fields"] == ["name", "email"] and e["typical_days"] == 5
    profile(t)
    nb = next(b for b in plan(t)["brokers"] if b["id"] == "newbroker")
    assert nb["method"] == "both" and nb["to"] == "privacy@newbroker.example"
    for bad in ({**good, "requires": ["fingerprint"]}, {**good, "privacy_email_source": ""}, {**good, "privacy_email": "nope"},
                {**good, "kind": "search", "privacy_email": "a@b.example"}, {**good, "typical_days": 500},
                {**good, "only_state": "ZZ"}, {**good, "form_fields": ["ssn"]}):
        assert t.admin.post("/api/admin/exposure/catalog", json=bad).status_code == 400, bad
    assert "optout" in exposure.KINDS
