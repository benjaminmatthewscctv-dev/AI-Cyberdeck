"""Part 7: "My exposure" — own identifiers only, consent, verified emails, link-outs for names, the WhatsMyName rules,
HIBP mapping, scoring, the catalog. Every HTTP call goes to an injected fake; nothing here touches the network."""
import asyncio
import hashlib
import json
import re
import smtplib
import time
from types import SimpleNamespace

import httpx
import pytest

from features_harness import DAD, DEV, KID, build
from guardian.guardian_features import accounts, api as fapi, assurance, exposure, people
from guardian.guardian_features.breach import BreachWatch

EMAIL = "mary.smith@example.com"
NAME, TOWN, PHONE, USER = "Rosalind Ellen Quill", "Huntsville, AL", "(256) 555-0142", "marysmith88"
SMTP_ENV = {"SMTP_URL": "smtp://guardian:pw@mail.example.net:587", "SMTP_FROM": "guardian@example.net"}
ROLES = {"moms-phone": "owner", "dads-phone": "verifier", "kids-phone": "owner"}

SITES = [   # WhatsMyName-shaped fixtures, one per rule outcome
    {"name": "FoundSite", "uri_check": "https://found.example/u/{account}", "e_code": 200, "e_string": "profile-card",
     "m_code": 404, "m_string": "Not Found", "known": ["a"], "cat": "social"},
    {"name": "MissingSite", "uri_check": "https://missing.example/u/{account}", "e_code": 200, "e_string": "profile-card",
     "m_code": 404, "m_string": "Not Found", "known": ["a"], "cat": "social"},
    {"name": "RateLimited", "uri_check": "https://busy.example/u/{account}", "e_code": 200, "e_string": "profile-card",
     "m_code": 429, "m_string": "", "known": ["a"], "cat": "social"},
    {"name": "Walled", "uri_check": "https://walled.example/u/{account}", "e_code": 200, "e_string": "profile-card",
     "m_code": 403, "m_string": "", "known": ["a"], "cat": "social"},
    {"name": "Protected", "uri_check": "https://protected.example/u/{account}", "e_code": 200, "e_string": "x",
     "m_code": 404, "m_string": "y", "known": ["a"], "cat": "social", "protection": ["cloudflare"]},
    {"name": "PostApi", "uri_check": "https://api.post.example/graphql", "uri_pretty": "https://post.example/user/{account}",
     "post_body": "{\"q\":\"{account}\"}", "headers": {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0 pretend"},
     "e_code": 200, "e_string": "\"id\":", "m_code": 404, "m_string": "Not Found", "known": ["a"], "cat": "coding"},
    {"name": "Inside", "uri_check": "https://inside.example/u/{account}", "e_code": 200, "e_string": "x",
     "m_code": 404, "m_string": "y", "known": ["a"], "cat": "misc"},
    {"name": "Slow", "uri_check": "https://slow.example/u/{account}", "e_code": 200, "e_string": "x",
     "m_code": 404, "m_string": "y", "known": ["a"], "cat": "misc"},
    {"name": "Adult", "uri_check": "https://adult.example/u/{account}", "e_code": 200, "e_string": "x",
     "m_code": 404, "m_string": "y", "known": ["a"], "cat": "xx NSFW xx"},
    {"name": "Ambiguous", "uri_check": "https://both.example/u/{account}", "e_code": 200, "e_string": "user",
     "m_code": 200, "m_string": "not found", "known": ["a"], "cat": "misc"},
    {"name": "Blogspotish", "uri_check": "https://{account}.blog.example/", "strip_bad_char": ".", "e_code": 200,
     "e_string": "_Widget", "m_code": 404, "m_string": "Blog not found", "known": ["a"], "cat": "blog"},
    {"name": "Broken", "uri_check": "https://broken.example/u/{account}", "e_code": 200, "e_string": "x",
     "m_code": 404, "m_string": "y", "known": ["a"], "cat": "misc", "valid": False},
]


class FakeNet:
    """HIBP, Gravatar and the fixture sites. Records every request so tests can assert what left the house."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.breaches: dict[str, list] = {}
        self.pastes: dict[str, list] = {}
        self.gravatar: set[str] = set()

    def text_seen(self) -> str:
        return "\n".join(f"{r.method} {r.url} {dict(r.headers)} {r.content.decode(errors='replace')}" for r in self.requests)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        u = request.url
        if u.host == "haveibeenpwned.com":
            assert request.headers.get("hibp-api-key") == "test-key"
            email = u.path.rsplit("/", 1)[1].replace("%40", "@")
            if "/breachedaccount/" in u.path:
                return httpx.Response(200, json=self.breaches[email]) if self.breaches.get(email) else httpx.Response(404)
            if "/pasteaccount/" in u.path:
                return httpx.Response(200, json=self.pastes[email]) if self.pastes.get(email) else httpx.Response(404)
        if u.host == "gravatar.com":
            h = u.path.strip("/").removesuffix(".json")
            if h in self.gravatar:
                return httpx.Response(200, json={"entry": [{"profileUrl": "https://gravatar.com/marysmith", "displayName": "Mary",
                                                            "thumbnailUrl": "https://0.gravatar.com/avatar/x"}]})
            return httpx.Response(404, text="User not found")
        if u.host == "found.example":
            return httpx.Response(200, text="<div class='profile-card'>hi</div>")
        if u.host == "missing.example":
            return httpx.Response(404, text="Not Found")
        if u.host == "busy.example":
            return httpx.Response(429, text="Too many requests")
        if u.host == "walled.example":
            return httpx.Response(403, text="<title>Just a moment...</title> cf-chl")
        if u.host == "api.post.example":
            return httpx.Response(200, text='{"data":{"id":42}}')
        if u.host == "slow.example":
            raise httpx.ReadTimeout("slow", request=request)
        if u.host == "both.example":
            return httpx.Response(200, text="user not found")
        if u.host.endswith("blog.example"):
            return httpx.Response(200, text="_WidgetManager")
        return httpx.Response(404, text="Not Found")


def resolver(host: str):
    return ["10.0.0.5"] if host == "inside.example" else ["93.184.216.34"]


def setup(tmp_path, *, key="test-key", env=None, sender=None, mailbox=None, sites=SITES, roles=ROLES, modules=(exposure,)):
    net = FakeNet()
    transport = httpx.MockTransport(net.handler)
    extra = {"covered_require_key": False, "exposure_env": env if env is not None else {}, "exposure_transport": transport, "exposure_resolver": resolver,
             "exposure_inline": True, "exposure_rate": 1000, "exposure_hibp_gap_s": 0, "exposure_wmn_sites": sites,
             "settings": SimpleNamespace(data_dir=tmp_path, public_host="home.example.net"), "roles_of": lambda h: dict(roles)}
    if sender is not None:
        extra["exposure_smtp_send"] = sender
    if mailbox is not None:
        extra["mailbox"] = mailbox
    c, admin, store, sent, deps, results = build(tmp_path, *modules, extra_deps=extra)
    deps["breach"] = BreachWatch(store, api_key=key, client=httpx.AsyncClient(transport=transport))
    ex = results[list(modules).index(exposure)]
    return c, admin, store, sent, deps, ex, net


def add(c, kind, value, headers=DEV, **kw):
    r = c.post("/api/f/exposure/identifiers", json={"kind": kind, "value": value, **kw}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


# ====================================================================== identifiers: own phone only, encrypted, masked
def test_identifiers_are_validated_masked_and_encrypted(tmp_path):
    c, admin, store, sent, deps, ex, net = setup(tmp_path)
    e = add(c, "email", "  Mary.Smith@Example.com ")["identifier"]
    p = add(c, "phone", PHONE)["identifier"]
    u = add(c, "username", "@" + USER)["identifier"]
    n = add(c, "name", "mary ellen smith")["identifier"]
    t = add(c, "city_state", "huntsville, alabama", label="home town")["identifier"]
    assert e["label"] == "m•••@example.com" and p["label"] == "•••-0142"
    assert u["label"] == "ma•••" and n["label"] == "M••• S•••"
    assert t["label"] == "H•••, AL" and t["name"] == "home town"
    assert p["verified"] is True and p["verified_how"] == "own_phone"
    assert add(c, "email", EMAIL)["identifier"]["id"] == e["id"]                      # de-duplicated by keyed hash
    raw = b"".join(bytes(r["value_enc"]) + r["value_hash"].encode() for r in store.q("SELECT * FROM exposure_identifiers"))
    for plain in (b"mary.smith", b"5550142", USER.encode(), b"Smith", b"Huntsville"):
        assert plain not in raw                                                          # encrypted at rest
    assert (tmp_path / exposure.KEY_FILE).exists()
    assert ex.plain("moms-phone")["city_state"][0][1] == "Huntsville, AL"
    for kind, bad in (("email", "not-an-email"), ("phone", "12"), ("username", "has space"), ("name", "R2D2"),
                      ("city_state", "Nowhere"), ("ssn", "123-45-6789")):
        assert c.post("/api/f/exposure/identifiers", json={"kind": kind, "value": bad}, headers=DEV).status_code == 400
    over = c.get("/api/f/exposure", headers=DEV).json()
    assert [i["kind"] for i in over["identifiers"]] == ["email", "phone", "username", "name", "city_state"]
    assert "mary" not in json.dumps(over["identifiers"]).lower()


def test_nobody_adds_or_touches_someone_elses_identifiers(tmp_path):
    c, admin, store, sent, deps, ex, net = setup(tmp_path)
    mine = add(c, "email", EMAIL)["identifier"]["id"]
    # the admin session cannot add anything (device auth only), and a body naming another member is refused
    assert admin.post("/api/f/exposure/identifiers", json={"kind": "email", "value": "x@example.com"}).status_code == 401
    r = c.post("/api/f/exposure/identifiers", json={"kind": "email", "value": "dad@example.com", "member": "dads-phone"}, headers=DEV)
    assert r.status_code == 403 and "your own" in r.json()["detail"]
    # another phone cannot verify, delete or see mom's items, or change her findings
    assert c.post(f"/api/f/exposure/identifiers/{mine}/verify", json={"code": "123456"}, headers=DAD).status_code == 404
    assert c.delete(f"/api/f/exposure/identifiers/{mine}", headers=DAD).status_code == 404
    assert c.get("/api/f/exposure", headers=DAD).json()["identifiers"] == []
    fid, _ = ex.upsert_finding("moms-phone", mine, "hibp_breaches", "breach", "Shop", None, "medium", {}, int(time.time()))
    assert c.post(f"/api/f/exposure/findings/{fid}", json={"status": "fixed"}, headers=DAD).status_code == 404
    assert c.delete(f"/api/f/exposure/identifiers/{mine}", headers=DEV).json()["ok"] is True
    assert store.q("SELECT COUNT(*) n FROM exposure_findings")[0]["n"] == 0             # findings go with the item


def test_circle_checks_need_the_members_own_consent(tmp_path):
    c, admin, store, sent, deps, ex, net = setup(tmp_path)
    store.touch_device("moms-phone", label="Mom")
    add(c, "email", EMAIL)                                     # self-declared (no SMTP): never used for someone else's check
    add(c, "username", USER)                                   # entered on her own phone: proven
    r = c.get("/api/f/exposure?member=moms-phone", headers=DAD)
    assert r.status_code == 403 and "Let my circle check my exposure" in r.json()["detail"]
    assert c.post("/api/f/exposure/scan", json={"member": "moms-phone"}, headers=DAD).status_code == 403
    # Part 8B: the subject is a circle member id picked from the list — a typed name is not accepted
    assert c.get("/api/f/exposure?member=Mom", headers=DAD).status_code == 404
    assert c.get("/api/f/exposure/consent", headers=DEV).json() == {"circle_ok": False}
    assert c.post("/api/f/exposure/consent", json={"circle_ok": True}, headers=DEV).json()["circle_ok"] is True
    seen = c.get("/api/f/exposure?member=moms-phone", headers=DAD).json()
    assert seen["member"] == "moms-phone" and [i["label"] for i in seen["identifiers"]] == ["ma•••"]   # proven only
    s = c.post("/api/f/exposure/scan", json={"member": "moms-phone"}, headers=DAD)
    assert s.status_code == 202
    assert c.get(f"/api/f/exposure/scan/{s.json()['scan_id']}", headers=DAD).status_code == 200
    # consent is not a role: a non-verifier still cannot look
    assert c.get("/api/f/exposure?member=moms-phone", headers=KID).status_code == 403
    assert c.get(f"/api/f/exposure/scan/{s.json()['scan_id']}", headers=KID).status_code == 404
    c.post("/api/f/exposure/consent", json={"circle_ok": False}, headers=DEV)
    assert c.get("/api/f/exposure?member=moms-phone", headers=DAD).status_code == 403
    assert c.get(f"/api/f/exposure/scan/{s.json()['scan_id']}", headers=DAD).status_code == 404


# ====================================================================== email verification
def test_without_smtp_email_is_self_declared_and_never_used_for_discovery(tmp_path):
    c, admin, store, sent, deps, ex, net = setup(tmp_path)
    net.gravatar.add(hashlib.sha256(EMAIL.encode()).hexdigest())
    v = add(c, "email", EMAIL)
    assert v["verification"]["method"] == "self_declared" and v["identifier"]["verified"] is False
    assert v["identifier"]["verified_how"] == "self_declared"
    assert c.post(f"/api/f/exposure/identifiers/{v['identifier']['id']}/verify", json={"resend": True}, headers=DEV).status_code == 409
    add(c, "username", USER)
    assert c.post("/api/f/exposure/scan", json={}, headers=DEV).status_code == 202
    hosts = {r.url.host for r in net.requests}
    assert "haveibeenpwned.com" in hosts                                          # breach + paste lookups still run
    assert "gravatar.com" not in hosts                                            # never profile discovery on it
    for r in net.requests:
        if r.url.host != "haveibeenpwned.com":
            assert "mary.smith" not in str(r.url) and b"mary.smith" not in r.content
    over = c.get("/api/f/exposure", headers=DEV).json()
    assert exposure.SELF_DECLARED_NOTE in over["notes"] and over["email_codes"] is False


def test_email_code_flow(tmp_path):
    outbox = []
    c, admin, store, sent, deps, ex, net = setup(tmp_path, env=SMTP_ENV, sender=lambda to, subject, body: outbox.append((to, subject, body)))
    r = add(c, "email", EMAIL)
    ver, iid = r["verification"], r["identifier"]["id"]
    assert ver["method"] == "email_code" and ver["sent"] is True and r["identifier"]["verified_how"] == "pending"
    code = re.search(r"\b(\d{6})\b", outbox[0][2]).group(1)
    assert outbox[0][0] == EMAIL and code not in json.dumps(r)                     # the code is only in the email
    assert store.q("SELECT code_hash FROM exposure_codes")[0]["code_hash"] != code
    assert c.post(f"/api/f/exposure/identifiers/{iid}/verify", json={"resend": True}, headers=DEV).status_code == 429   # 1 a minute
    wrong = "000000" if code != "000000" else "111111"
    bad = c.post(f"/api/f/exposure/identifiers/{iid}/verify", json={"code": wrong}, headers=DEV)
    assert bad.status_code == 400 and "4 tries left" in bad.json()["detail"]
    ok = c.post(f"/api/f/exposure/identifiers/{iid}/verify", json={"code": code}, headers=DEV).json()
    assert ok == {"verified": True, "verified_how": "code", "message": "Thank you — the email is confirmed."}
    assert c.get("/api/f/exposure", headers=DEV).json()["identifiers"][0]["verified"] is True
    # expiry and the attempt limit
    r2 = add(c, "email", "other@example.com")["identifier"]["id"]
    store.x("UPDATE exposure_codes SET expires=0 WHERE identifier_id=?", (r2,))
    assert c.post(f"/api/f/exposure/identifiers/{r2}/verify", json={"code": "123456"}, headers=DEV).status_code == 410
    r3 = add(c, "email", "third@example.com")["identifier"]["id"]
    c3 = re.search(r"\b(\d{6})\b", outbox[-1][2]).group(1)
    w3 = "000000" if c3 != "000000" else "111111"
    for _ in range(exposure.CODE_ATTEMPTS):
        c.post(f"/api/f/exposure/identifiers/{r3}/verify", json={"code": w3}, headers=DEV)
    assert c.post(f"/api/f/exposure/identifiers/{r3}/verify", json={"code": c3}, headers=DEV).status_code == 429


def test_a_failed_send_falls_back_to_self_declared(tmp_path):
    def boom(to, subject, body):
        raise smtplib.SMTPException("nope")
    c, admin, store, sent, deps, ex, net = setup(tmp_path, env=SMTP_ENV, sender=boom)
    v = add(c, "email", EMAIL)["verification"]
    assert v["method"] == "self_declared" and v["sent"] is False


def test_the_connected_mailbox_confirms_its_own_address(tmp_path):
    seen = []

    async def account_address(device):
        seen.append(device)
        return EMAIL if device == "moms-phone" else None
    c, admin, store, sent, deps, ex, net = setup(tmp_path, env=SMTP_ENV, sender=lambda *a: None,
                                                 mailbox=SimpleNamespace(account_address=account_address))
    v = add(c, "email", EMAIL)
    assert v["verification"]["method"] == "mailbox" and v["identifier"]["verified_how"] == "mailbox"
    other = add(c, "email", EMAIL, headers=DAD)                                        # dad's phone: not his mailbox
    assert other["verification"]["method"] == "email_code" and seen == ["moms-phone", "dads-phone"]


def test_smtp_sender_insists_on_starttls(monkeypatch):
    calls = []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            calls.append(("connect", host, port))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def ehlo(self):
            calls.append("ehlo")

        def starttls(self, context):
            calls.append("starttls")

        def login(self, user, pw):
            calls.append(("login", user))

        def send_message(self, msg):
            calls.append(("send", msg["To"], msg["From"]))
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    cfg = exposure.smtp_config(SMTP_ENV)
    assert cfg["host"] == "mail.example.net" and cfg["port"] == 587 and cfg["ssl"] is False
    exposure.smtp_send(cfg, EMAIL, "Your Guardian code", "123456")
    assert calls.index("starttls") < calls.index(("login", "guardian")) < calls.index(("send", EMAIL, "guardian@example.net"))
    assert exposure.smtp_config({"SMTP_URL": "smtp://h"}) is None and exposure.smtp_config({}) is None


# ====================================================================== HIBP mapping, scoring, next steps
def _hibp(net, n_extra=0):
    net.breaches[EMAIL] = [
        {"Name": "BigShop", "Title": "Big Shop", "Domain": "bigshop.example", "BreachDate": "2023-04-01",
         "DataClasses": ["Email addresses", "Passwords"]},
        {"Name": "Forum", "Title": "Old Forum", "Domain": "forum.example", "BreachDate": "2016-02-01",
         "DataClasses": ["Email addresses", "Usernames"]},
        {"Name": "Agency", "Title": "Records Co", "Domain": "", "BreachDate": "2021-01-01",
         "DataClasses": ["Email addresses", "Social security numbers"]},
    ] + [{"Name": f"Extra{i}", "Title": f"Extra {i}", "Domain": f"x{i}.example", "BreachDate": "2020-01-01",
          "DataClasses": ["Email addresses"]} for i in range(n_extra)]
    net.pastes[EMAIL] = [{"Source": "Pastebin", "Id": "AbC123", "Title": "dump", "Date": "2024-05-01T00:00:00Z", "EmailCount": 900}]


def test_hibp_breaches_and_pastes_become_findings(tmp_path):
    c, admin, store, sent, deps, ex, net = setup(tmp_path, env=SMTP_ENV, sender=lambda *a: None)
    _hibp(net, n_extra=2)
    iid = add(c, "email", EMAIL)["identifier"]["id"]
    s = c.post("/api/f/exposure/scan", json={}, headers=DEV)
    assert s.status_code == 202 and s.json()["identifiers"] == 1
    st = c.get(f"/api/f/exposure/scan/{s.json()['scan_id']}", headers=DEV).json()
    assert st["status"] == "done" and st["found"]["breaches"] == 5 and st["found"]["pastes"] == 1
    over = c.get("/api/f/exposure", headers=DEV).json()
    f = {x["title"]: x for x in over["findings"]}
    assert f["Big Shop"]["severity"] == "high" and f["Old Forum"]["severity"] == "medium"
    assert f["Big Shop"]["details"]["data_classes"] == ["Email addresses", "Passwords"]
    assert f["Big Shop"]["links"][0] == {"label": "Go to bigshop.example", "url": "https://bigshop.example"}
    assert any("2-step" in s for s in f["Big Shop"]["steps"])
    assert any("credit freeze" in s for s in f["Records Co"]["steps"])
    assert any("email alias service" in s for s in f["Big Shop"]["steps"])           # 5 leaks for one email
    paste = next(x for x in over["findings"] if x["kind"] == "paste")
    assert paste["severity"] == "high" and paste["url"] == "https://pastebin.com/AbC123" and "today" in paste["steps"][0]
    assert over["summary"] == {"breaches": 5, "pastes": 1, "brokers_open": 0, "profiles": 0, "fixed": 0}
    assert over["score"] == 100 - (12 + 6 + 12 + 6 + 6 + 20)
    assert over["next_steps"][0]["text"].startswith("Your email was in a public paste") and len(over["next_steps"]) == 3
    # nothing of a leak's contents is stored: only names of data kinds
    blob = json.dumps([dict(r) for r in store.q("SELECT details_json, title, url FROM exposure_findings")])
    assert "Password1" not in blob and "dump" not in blob
    # re-check a day later: no duplicates; fixing one raises the score
    store.x("UPDATE exposure_last SET last_full=last_full-?", (exposure.SCAN_EVERY_S + 1,))
    c.post("/api/f/exposure/scan", json={}, headers=DEV)
    assert store.q("SELECT COUNT(*) n FROM exposure_findings WHERE identifier_id=?", (iid,))[0]["n"] == 6
    r = c.post(f"/api/f/exposure/findings/{f['Big Shop']['id']}", json={"status": "done"}, headers=DEV).json()
    assert r["status"] == "fixed"
    c.post(f"/api/f/exposure/findings/{f['Old Forum']['id']}", json={"status": "not_me"}, headers=DEV)
    after = c.get("/api/f/exposure", headers=DEV).json()
    assert after["score"] == over["score"] + 12 + 6 and after["summary"]["fixed"] == 1
    assert c.post(f"/api/f/exposure/findings/{f['Big Shop']['id']}", json={"status": "maybe"}, headers=DEV).status_code == 400


def test_without_the_key_breach_lookups_are_skipped_calmly(tmp_path):
    c, admin, store, sent, deps, ex, net = setup(tmp_path, key="")
    add(c, "email", EMAIL)
    c.post("/api/f/exposure/scan", json={}, headers=DEV)
    assert not any(r.url.host == "haveibeenpwned.com" for r in net.requests)
    over = c.get("/api/f/exposure", headers=DEV).json()
    assert exposure.NO_KEY_NOTE in over["notes"] and over["breach_lookups"] is False
    assert "Breach lookups need the key" in exposure.NO_KEY_NOTE
    st = c.get(f"/api/f/exposure/scan/{over['last_scan']['scan_id']}", headers=DEV).json()
    assert st["status"] == "done" and exposure.NO_KEY_NOTE in st["notes"]


def test_hibp_busy_is_a_note_not_a_failure(tmp_path):
    c, admin, store, sent, deps, ex, net = setup(tmp_path)
    add(c, "email", EMAIL)

    def busy(request):
        net.requests.append(request)
        return httpx.Response(429, json={"message": "slow down"})
    deps["breach"] = BreachWatch(store, api_key="test-key", client=httpx.AsyncClient(transport=httpx.MockTransport(busy)))
    c.post("/api/f/exposure/scan", json={}, headers=DEV)
    st = ex.scan_status(ex.last_scan("moms-phone")["scan_id"])
    assert st["status"] == "done" and any("busy" in n for n in st["notes"])


def test_scoring_unit():
    f = lambda kind, sev, status="open": {"kind": kind, "severity": sev, "status": status}   # noqa: E731
    assert exposure.score([]) == 100
    assert exposure.score([f("paste", "high"), f("breach", "high", "fixing")]) == 100 - 20 - 6
    assert exposure.score([f("breach", "high", "fixed"), f("profile", "low", "ignored")]) == 100
    assert exposure.score([f("paste", "high")] * 10) == 0


# ====================================================================== the guardrail: names never leave the house
def test_name_town_and_phone_are_never_sent_anywhere(tmp_path):
    c, admin, store, sent, deps, ex, net = setup(tmp_path, env=SMTP_ENV, sender=lambda *a: None,
                                                 mailbox=SimpleNamespace(account_address=lambda d: EMAIL))
    _hibp(net)
    net.gravatar.add(hashlib.sha256(EMAIL.encode()).hexdigest())
    for kind, value in (("email", EMAIL), ("name", NAME), ("city_state", TOWN), ("phone", PHONE), ("username", USER)):
        add(c, kind, value)
    assert c.post("/api/f/exposure/scan", json={}, headers=DEV).status_code == 202
    b = c.get("/api/f/exposure/brokers", headers=DEV)
    assert b.headers["cache-control"] == "no-store"
    brokers = {x["id"]: x for x in b.json()["brokers"]}
    assert "Rosalind-Quill" in brokers["spokeo"]["search_url"] and "Huntsville" in brokers["spokeo"]["search_url"]
    assert brokers["usphonebook"]["search_url"].endswith("/256-555-0142")
    seen = net.text_seen()
    for secret in ("Rosalind", "Ellen", "Quill", "Huntsville", "Alabama", "555-0142", "5550142"):
        assert secret.lower() not in seen.lower(), secret
    assert {r.url.host for r in net.requests} >= {"haveibeenpwned.com", "gravatar.com", "found.example"}
    # gravatar was asked by hash only, and its picture was never loaded
    g = [r for r in net.requests if r.url.host == "gravatar.com"]
    assert g and str(g[0].url) == f"https://gravatar.com/{hashlib.sha256(EMAIL.encode()).hexdigest()}.json"
    assert not any("/avatar/" in r.url.path or r.url.host.endswith(".gravatar.com") for r in net.requests)
    # nothing pre-filled was stored
    blob = json.dumps([dict(r) for r in store.q("SELECT * FROM exposure_findings")] + [dict(r) for r in store.q("SELECT * FROM exposure_scans")])
    assert "Quill" not in blob and "Huntsville" not in blob


def test_people_search_checklist_and_90_day_recheck(tmp_path):
    c, admin, store, sent, deps, ex, net = setup(tmp_path)
    b = c.get("/api/f/exposure/brokers", headers=DEV).json()
    assert b["brokers"] and all(x["status"] == "not_checked" for x in b["brokers"])
    spokeo = next(x for x in b["brokers"] if x["id"] == "spokeo")
    assert spokeo["search_url"] is None and set(spokeo["missing"]) == {"name", "state", "city"}
    assert spokeo["optout_url"] == "https://www.spokeo.com/optout" and len(spokeo["steps"]) == 6
    assert {s["id"] for s in b["searches"]} >= {"search_name_city", "search_name_phone", "search_email", "reverse_image"}
    assert {s["name"] for s in b["paid_alternatives"]["services"]} >= {"Incogni (paid removal service)"}
    assert "does not endorse" in b["paid_alternatives"]["note"]
    add(c, "name", NAME)
    add(c, "email", EMAIL)
    s = {x["id"]: x for x in c.get("/api/f/exposure/brokers", headers=DEV).json()["searches"]}
    assert s["search_name_city"]["search_url"] is None and s["search_name_city"]["missing"] == ["city"]
    assert s["search_email"]["search_url"] == "https://www.google.com/search?q=%22mary.smith%40example.com%22"
    assert s["reverse_image"]["search_url"] is None and "photo" in " ".join(s["reverse_image"]["steps"])
    assert c.post("/api/f/exposure/brokers/spokeo", json={"status": "found"}, headers=DEV).json()["status"] == "found"
    assert c.post("/api/f/exposure/brokers/thatsthem", json={"status": "not_listed"}, headers=DEV).status_code == 200
    assert c.post("/api/f/exposure/brokers/nope", json={"status": "found"}, headers=DEV).status_code == 404
    assert c.post("/api/f/exposure/brokers/spokeo", json={"status": "sure"}, headers=DEV).status_code == 400
    over = c.get("/api/f/exposure", headers=DEV).json()
    assert over["summary"]["brokers_open"] == 1 and not any(f["source_id"] == "thatsthem" for f in over["findings"])
    assert any(s["text"].startswith("Ask Spokeo") for s in over["next_steps"])
    c.post("/api/f/exposure/brokers/spokeo", json={"status": "requested"}, headers=DEV)
    prog = c.get("/api/f/exposure/brokers", headers=DEV).json()["progress"]
    assert prog["checked"] == 2 and prog["requested"] == 1 and prog["not_listed"] == 1
    now = int(time.time())
    assert asyncio.run(ex.recheck_brokers(now + 30 * exposure.DAY)) == 0
    assert asyncio.run(ex.recheck_brokers(now + exposure.BROKER_RECHECK_S + 10)) == 1
    assert len(sent) == 1 and sent[0][0] == "moms-phone" and "Spokeo" in sent[0][2] and sent[0][3] is False
    assert asyncio.run(ex.recheck_brokers(now + exposure.BROKER_RECHECK_S + 20)) == 0 and len(sent) == 1   # told once
    st = {x["id"]: x["status"] for x in c.get("/api/f/exposure/brokers", headers=DEV).json()["brokers"]}
    assert st["spokeo"] == "check_again"


# ====================================================================== WhatsMyName rules + the SSRF guard
def test_whatsmyname_rules_on_fixtures(tmp_path):
    net = FakeNet()
    uc = exposure.UsernameCheck(sites=SITES, transport=httpx.MockTransport(net.handler), resolver=resolver, per_s=1000)
    out = asyncio.run(uc.run("mary.s88"))
    assert [m["site"] for m in out["possible_match"]] == ["Blogspotish", "FoundSite", "PostApi"]
    post = next(m for m in out["possible_match"] if m["site"] == "PostApi")
    assert post["url"] == "https://post.example/user/mary.s88"
    assert out["not_found"] == 1                                                     # only MissingSite
    unable = {u["site"] for u in out["unable_to_check"]}
    assert unable == {"RateLimited", "Walled", "Protected", "Ambiguous"}             # a block is never "not found"
    assert {u["site"] for u in out["failed"]} == {"Inside", "Slow"}
    hosts = [r.url.host for r in net.requests]
    assert "protected.example" not in hosts and "inside.example" not in hosts         # never requested
    assert "adult.example" not in hosts and "broken.example" not in hosts
    assert "marys88.blog.example" in hosts                                           # strip_bad_char applied
    for r in net.requests:
        assert r.headers["user-agent"] == exposure.USER_AGENT                        # honest, even where the dataset suggests a browser
    pr = next(r for r in net.requests if r.url.host == "api.post.example")
    assert pr.method == "POST" and json.loads(pr.content) == {"q": "mary.s88"}
    assert out["total"] == 10 and out["checked"] == 9


def test_wmn_evaluate_unit():
    site = {"e_code": 200, "e_string": "profile", "m_code": 404, "m_string": "missing"}
    assert exposure.wmn_evaluate(site, 200, "<div>profile</div>") == "possible_match"
    assert exposure.wmn_evaluate(site, 404, "missing") == "not_found"
    assert exposure.wmn_evaluate(site, 503, "missing") == "unable_to_check"
    assert exposure.wmn_evaluate({**site, "m_code": 429, "m_string": ""}, 429, "slow down") == "unable_to_check"
    assert exposure.wmn_evaluate({**site, "m_code": 404}, 404, "missing - attention required captcha") == "unable_to_check"
    assert exposure.wmn_evaluate(site, 302, "") == "unable_to_check"
    same = {"e_code": 200, "e_string": "user", "m_code": 200, "m_string": "nope"}
    assert exposure.wmn_evaluate(same, 200, "user") == "possible_match"
    assert exposure.wmn_evaluate(same, 200, "nope") == "not_found"
    assert exposure.wmn_evaluate(same, 200, "user nope") == "unable_to_check"


def test_ssrf_guard_blocks_private_and_metadata_addresses():
    for ip in ("127.0.0.1", "10.1.2.3", "192.168.1.10", "172.16.0.1", "169.254.169.254", "100.101.102.103", "0.0.0.0",
               "::1", "fd00::1", "fe80::1", "::ffff:127.0.0.1", "fd00:ec2::254", "224.0.0.1"):
        assert exposure.ip_allowed(ip) is False, ip
    assert exposure.ip_allowed("93.184.216.34") and exposure.ip_allowed("2606:4700::1111")

    def run(url, res=lambda h: ["93.184.216.34"]):
        return asyncio.run(exposure.guard(url, res))
    run("https://example.com/u/x")
    for bad in ("http://127.0.0.1/", "http://169.254.169.254/latest/meta-data/", "https://localhost/", "https://printer.local/",
                "https://deck.tail06adb8.ts.net/", "ftp://example.com/", "https://example.com:8443/", "https://user:pw@example.com/",
                "https://intranet/"):
        with pytest.raises(exposure.Blocked):
            run(bad)
    with pytest.raises(exposure.Blocked):
        run("https://rebind.example/", lambda h: ["93.184.216.34", "10.0.0.1"])         # any private answer refuses
    with pytest.raises(exposure.Blocked):
        run("https://metadata.example/", lambda h: ["169.254.169.254"])

    # a redirect towards a private address is refused before it is requested
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if request.url.host == "public.example":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})
        return httpx.Response(200, text="secret")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await exposure.fetch(c, "GET", "https://public.example/", follow=3, resolver=lambda h: ["93.184.216.34"])
    with pytest.raises(exposure.Blocked):
        asyncio.run(go())
    assert seen == ["https://public.example/"]


def test_rate_limit_and_politeness_constants():
    assert exposure.REQ_PER_S == 4 and exposure.SITE_TIMEOUT_S == 6
    assert exposure.USER_AGENT == "GuardianExposureCheck/1.0 (personal self-check)"
    clock = [100.0]
    starts = []

    async def sleep(s):
        clock[0] += s

    async def go():
        lim = exposure.RateLimiter(4, clock=lambda: clock[0], sleep=sleep)
        for _ in range(9):
            starts.append(await lim.wait())
    asyncio.run(go())
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert all(g >= 0.25 - 1e-9 for g in gaps) and starts[-1] - starts[0] >= 2.0


def test_one_full_check_per_identifier_per_day(tmp_path):
    c, admin, store, sent, deps, ex, net = setup(tmp_path)
    assert c.post("/api/f/exposure/scan", json={}, headers=DEV).status_code == 400          # nothing to check yet
    add(c, "username", USER)
    assert c.post("/api/f/exposure/scan", json={}, headers=DEV).status_code == 202
    again = c.post("/api/f/exposure/scan", json={}, headers=DEV)
    assert again.status_code == 429 and int(again.headers["retry-after"]) > 80000 and "24 hours" in again.json()["detail"]
    add(c, "email", EMAIL)                                                                 # a new item may be checked now
    r = c.post("/api/f/exposure/scan", json={}, headers=DEV).json()
    assert r["identifiers"] == 1 and len(r["skipped"]) == 1
    st = c.get(f"/api/f/exposure/scan/{r['scan_id']}", headers=DEV).json()
    assert st["status"] == "done"
    first = ex.scan_status(r["scan_id"] - 1)
    u = next(iter(first["usernames"].values()))
    assert u["possible_match"] == 3 and "RateLimited" in u["unable_to_check"] and "Slow" in u["failed"]


def test_monthly_rescan_alerts_only_on_new_leaks(tmp_path):
    c, admin, store, sent, deps, ex, net = setup(tmp_path)
    net.breaches[EMAIL] = [{"Name": "BigShop", "Title": "Big Shop", "Domain": "bigshop.example", "DataClasses": ["Passwords"]}]
    add(c, "email", EMAIL)
    c.post("/api/f/exposure/scan", json={}, headers=DEV)
    assert sent == []                                                                    # the person is looking: no push
    now = int(time.time())
    assert asyncio.run(ex.tick(now + 2 * exposure.DAY))["rescanned"] == 0              # not a month yet
    net.breaches[EMAIL].append({"Name": "NewCo", "Title": "New Co", "Domain": "newco.example", "DataClasses": ["Email addresses"]})
    net.pastes[EMAIL] = [{"Source": "Pastebin", "Id": "Zz9", "Date": "2026-10-01T00:00:00Z"}]
    assert asyncio.run(ex.tick(now + exposure.MONTHLY_S + 10))["rescanned"] == 1
    cats = {(s[1], s[3]) for s in sent}
    assert cats == {("exposure_paste", True), ("exposure_breach", False)}
    assert "New Co" in next(s[2] for s in sent if s[1] == "exposure_breach")
    sent.clear()
    assert asyncio.run(ex.tick(now + exposure.MONTHLY_S + 20))["rescanned"] == 0 and sent == []


# ====================================================================== the catalog
def test_bundled_catalog_is_real_and_complete():
    cat = exposure.builtin()
    entries = cat["entries"]
    ids = [e["id"] for e in entries]
    assert len(ids) == len(set(ids)) and cat["built"] >= "2026-10-21"
    kinds = exposure.catalog_counts(entries)
    for k in ("breach", "paste", "broker", "profile", "search", "credit", "gov", "account", "phone", "google"):
        assert kinds.get(k), k
    assert kinds["broker"] >= 8 and kinds["google"] >= 8
    for e in entries:
        assert e["kind"] in exposure.KINDS and e["steps"] and e["source"] and e["url"].startswith("https://")
        assert e["checked"] and e["final_url"].startswith("https://")
        # every page answered a script, or (bot walls) was checked by hand in a real browser
        assert (e.get("http_status") and 200 <= e["http_status"] < 400) or "browser" in e.get("checked_how", "")
        assert set(e["needs"]) <= set(exposure.NEEDS)
        if e["kind"] == "broker":
            assert e["optout_url"].startswith("https://") and not e["automated"]
        if e.get("search_url_template"):
            assert set(exposure.needs_of(e["search_url_template"])) <= set(e["needs"])
        assert not exposure.DESTRUCTIVE_CODES.search(json.dumps(e)), e["id"]
    assert {e["id"] for e in entries if e["automated"]} == {"hibp_breaches", "hibp_pastes", "gravatar", "whatsmyname"}
    assert all("ariacodez.ai guide" in e["source"] for e in entries if e["kind"] in ("google",))
    phone = " ".join(next(e for e in entries if e["id"] == "phone_hijack_codes")["steps"])
    for code in ("*#21#", "*#61#", "*#62#", "*#67#", "##002#", "*#33#", "*#06#", "*73", "*72"):
        assert code in phone
    iphone = next(e for e in entries if e["id"] == "iphone_access_check")["steps"]
    assert len(iphone) == 6
    assert all(d["reason"] for d in cat["dropped"])                                  # every dropped page says why
    first = [e["id"] for e in entries if e["kind"] == "broker"][:5]
    assert first == ["whitepages", "spokeo", "beenverified", "intelius", "mylife"]      # the guide's checklist order
    # radaris.com and peekyou.com now show court-ordered domain-transfer notices: dropped, with the reason
    assert {"radaris", "peekyou"} <= {d["id"] for d in cat["dropped"]}


def test_bundled_whatsmyname_dataset_and_license():
    lic = (exposure.DATA / "wmn-LICENSE.txt").read_text(encoding="utf-8")
    assert "Attribution-ShareAlike 4.0 International" in lic and "WhatsMyName" in lic and "Micah Hoffman" in lic
    sites = exposure.wmn_sites()
    assert len(sites) > 500
    uc = exposure.UsernameCheck(sites=sites)
    todo, protected = uc.eligible()
    assert todo and protected and not any(s.get("cat") == "xx NSFW xx" for s in todo + protected)
    for s in todo:
        method, url, headers, body = exposure.wmn_request(s, "someone")
        assert url.startswith(("http://", "https://")) and headers["User-Agent"] == exposure.USER_AGENT
        assert ("someone" in url) or (body and "someone" in body)
        assert isinstance(s["e_code"], int) and isinstance(s["m_code"], int)


def test_owner_can_extend_and_hide_the_catalog(tmp_path):
    c, admin, store, sent, deps, ex, net = setup(tmp_path)
    good = {"id": "videotool", "name": "Tool from the video", "kind": "broker", "url": "https://tool.example/",
            "optout_url": "https://tool.example/optout", "search_url_template": "https://tool.example/p/{first_dash}-{last_dash}",
            "steps": ["Search your name.", "Open the opt-out page."], "source": "https://tool.example/"}
    r = admin.post("/api/admin/exposure/catalog", json=good)
    assert r.status_code == 200 and r.json()["entry"]["needs"] == ["name"] and r.json()["entry"]["automated"] is False
    assert any(e["id"] == "videotool" for e in c.get("/api/f/exposure/catalog", headers=DEV).json()["entries"])
    add(c, "name", NAME)
    b = {x["id"]: x for x in c.get("/api/f/exposure/brokers", headers=DEV).json()["brokers"]}
    assert b["videotool"]["search_url"] == "https://tool.example/p/Rosalind-Quill"
    bad_cases = [
        {**good, "automated": True},
        {**good, "url": "http://tool.example/"},
        {**good, "search_url_template": "https://tool.example/?q={ssn}"},
        {**good, "search_url_template": "https://{city}.example/"},
        {**good, "id": "spokeo"},
        {**good, "kind": "dossier"},
        {**good, "steps": ["Dial *2767*3855# to start over."]},
        {**good, "steps": ["Dial *#*#7780#*#* to fix it."]},
        {**good, "source": ""},
        {**good, "scrape": True},
        {**good, "steps": []},
    ]
    for bad in bad_cases:
        assert admin.post("/api/admin/exposure/catalog", json=bad).status_code == 400, bad
    assert c.post("/api/admin/exposure/catalog", json=good, headers=DEV).status_code == 401      # admin only
    # built-in entries are hidden, never deleted
    assert admin.post("/api/admin/exposure/catalog/spokeo/hide", json={}).json() == {"ok": True, "id": "spokeo", "hidden": True, "builtin": True}
    assert not any(e["id"] == "spokeo" for e in c.get("/api/f/exposure/catalog", headers=DEV).json()["entries"])
    assert not any(x["id"] == "spokeo" for x in c.get("/api/f/exposure/brokers", headers=DEV).json()["brokers"])
    adm = admin.get("/api/f/exposure/catalog").json()
    assert next(e for e in adm["entries"] if e["id"] == "spokeo")["hidden"] is True and "dropped" in adm
    admin.post("/api/admin/exposure/catalog/spokeo/hide", json={"hidden": False})
    assert any(e["id"] == "spokeo" for e in c.get("/api/f/exposure/catalog", headers=DEV).json()["entries"])
    assert admin.post("/api/admin/exposure/catalog/nothing/hide", json={}).status_code == 404
    assert admin.delete("/api/admin/exposure/catalog/spokeo").status_code in (404, 405)


def test_playbooks_route(tmp_path):
    c, admin, store, sent, deps, ex, net = setup(tmp_path)
    p = c.get("/api/f/exposure/playbooks", headers=DEV).json()
    assert set(p) == set(exposure.PLAYBOOK_KINDS)
    assert any(e["id"] == "phone_hijack_codes" for e in p["phone"]) and len(p["google"]) >= 8
    assert any(e["id"] == "password_lockdown" for e in p["account"])
    assert admin.get("/api/f/exposure/playbooks").status_code == 200
    assert c.get("/api/f/exposure/playbooks").status_code == 401


# ====================================================================== the rest of the house
def test_family_summary_is_counts_only_and_transparency_lists_it(tmp_path):
    c, admin, store, sent, deps, ex, net = setup(tmp_path, env=SMTP_ENV, sender=lambda *a: None)
    _hibp(net)
    add(c, "email", EMAIL)
    add(c, "name", NAME)
    c.post("/api/f/exposure/scan", json={}, headers=DEV)
    s = exposure.summary(store, "home")
    assert s["members"] == 1 and s["breaches"] == 3 and s["pastes"] == 1 and s["last_scan"]
    blob = json.dumps(s)
    assert "@" not in blob and "Quill" not in blob and "Big Shop" not in blob
    assert any(r["store"] == "My exposure" for r in people.RETENTION)


def test_assurance_accounts_layer_counts_a_recent_exposure_check(tmp_path):
    c, admin, store, sent, deps, ex, net = setup(tmp_path, modules=(accounts, exposure, assurance))
    store.touch_device("moms-phone", label="Mom")

    def gaps():
        return [m for m in assurance.members(store, deps, "home") if m["device"] == "moms-phone"][0]["gaps"]
    assert any("No email is watched for leaks" in g and "My exposure" in g for g in gaps())
    net.breaches[EMAIL] = [{"Name": "BigShop", "Title": "Big Shop", "DataClasses": ["Passwords"]}]
    add(c, "email", EMAIL)
    c.post("/api/f/exposure/scan", json={}, headers=DEV)
    assert exposure.checked_recently(store, "moms-phone")
    g = gaps()
    assert not any("No email is watched" in x for x in g)
    assert any("5 account step(s)" in x for x in g)                                  # the open leak needs a password change
    store.x("UPDATE exposure_scans SET ts=ts-?", (exposure.ASSURANCE_WINDOW_S + 10,))
    assert not exposure.checked_recently(store, "moms-phone")


def test_exposure_is_an_area_module_after_mailbox_and_before_assurance():
    mods = list(fapi.AREA_MODULES)
    assert mods.index("mailbox") < mods.index("exposure") < mods.index("assurance")


def test_mailbox_reports_only_its_own_address(tmp_path):
    from guardian.guardian_features import mailbox
    from guardian.guardian_features.store import Store
    calls = []

    def handler(request):
        calls.append(f"{request.url.host}{request.url.path}")
        assert request.headers["authorization"] == "Bearer acc-1"
        if request.url.path == "/gmail/v1/users/me/profile":
            return httpx.Response(200, json={"emailAddress": "Mary.Smith@Example.com", "messagesTotal": 10})
        return httpx.Response(403, json={"error": "needs User.Read"})
    store = Store(tmp_path / "m.db")
    store.ensure(mailbox.SCHEMA)
    env = {"GMAIL_CLIENT_ID": "g", "GMAIL_CLIENT_SECRET": "s", "MS_CLIENT_ID": "m", "MS_CLIENT_SECRET": "t"}
    mb = mailbox.Mailbox(store, {"settings": SimpleNamespace(data_dir=tmp_path, public_host="h")}, env=env,
                         transport=httpx.MockTransport(handler))
    f, now = mb.fernet(), int(time.time())
    for device, provider in (("moms-phone", "gmail"), ("dads-phone", "outlook")):
        store.x("INSERT INTO mail_accounts(device,household,provider,enc_refresh,enc_access,access_expires,connected_ts) "
                "VALUES(?,?,?,?,?,?,?)", (device, "home", provider, f.encrypt(b"ref-1"), f.encrypt(b"acc-1"), now + 3600, now))
    assert asyncio.run(mb.account_address("moms-phone")) == EMAIL
    assert asyncio.run(mb.account_address("dads-phone")) is None                     # Graph refused: simply not known
    assert asyncio.run(mb.account_address("kids-phone")) is None                     # nothing connected: nothing asked
    assert calls == ["gmail.googleapis.com/gmail/v1/users/me/profile", "graph.microsoft.com/v1.0/me"]
    assert not (tmp_path / exposure.KEY_FILE).exists() and (tmp_path / mailbox.KEY_FILE).exists()   # separate keys
