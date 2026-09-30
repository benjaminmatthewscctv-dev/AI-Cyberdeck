"""Security Center add-ons: URL signals, redaction, attack shapes, sealed envelopes, clusters, ingest."""
import base64
import json
import sqlite3

import pytest

from guardian.guardian_addons import attackshape, sealed, signals
from guardian.guardian_addons.clusters import ClusterStore, normalize, template_hash
from guardian.guardian_addons.redact import redact, spoken_digits_to_numeric


# ---------------------------------------------------------------- signals
def names(url, **kw):
    return {s.name for s in signals.url_signals(url, **kw)}


def test_signals_catch_brand_junk_and_stay_quiet_on_official():
    assert {"brand_junk", "lure_words"} <= names("https://paypal-secure-login-verify.com/")
    assert "brand_in_subdomain" in names("https://paypal.com.account-verify.xyz/login")
    assert names("https://www.paypal.com/signin") == set()
    assert names("https://accounts.google.com/") == set()


def test_signals_structural_tricks():
    assert "userinfo" in names("http://paypal.com@203.0.113.7/login")
    assert "ip_literal" in names("http://203.0.113.7/login")
    assert "punycode" in names("https://xn--pypal-4ve.com/")
    assert "homoglyph" in names("https://раypal.com/")            # Cyrillic а
    assert "free_hosting" in names("https://chase-alerts.weebly.com/")
    assert "shortener" in names("https://bit.ly/3abc")
    assert "hyphens" in names("https://secure-account-update-center.top/")
    assert "suspicious_tld" in names("https://anything.top/")


def test_signals_online_enrichment_is_additive_and_scored():
    base = signals.score(signals.url_signals("https://chase-secure-alerts.com/"))
    with_age = signals.score(signals.url_signals("https://chase-secure-alerts.com/", age_days=2, cert_age_days=1))
    assert with_age > base
    assert "domain_age" in names("https://example-thing.com/", age_days=3)
    assert "cert_age" in names("https://example-thing.com/", cert_age_days=1)


# ---------------------------------------------------------------- redaction
def test_redact_strips_identifiers_but_keeps_shape():
    r = redact("my name is Ben and my social is 412-55-6789, routing 062000019, card 4111 1111 1111 1111, "
               "the code is 483921, I owe $4,000, send it to bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq")
    for tag in ("[NAME]", "[SSN]", "[ROUTING]", "[CARD]", "[CODE]", "[CRYPTO]"):
        assert tag in r.text
    assert "$4,000" in r.text                     # amounts are training signal, kept
    assert "412-55-6789" not in r.text and "4111" not in r.text and "062000019" not in r.text
    assert r.indicators == [{"kind": "crypto", "value": "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq"}]


def test_redact_spoken_numbers_and_luhn_gate():
    assert "[SSN]" in redact("four one two five five six seven eight nine").text
    assert spoken_digits_to_numeric("one two") == "one two"          # short runs untouched
    assert "[CARD]" not in redact("order 1234 5678 9012 3456").text  # fails Luhn -> not a card
    assert "[CARD]" in redact("card 5555 5555 5555 4444").text


def test_redact_returns_callback_numbers_as_indicators():
    r = redact("call me back at 256-555-0199 or email refund@irs-help.com")
    assert r.text.count("[PHONE]") == 1 and "[EMAIL]" in r.text
    assert {i["kind"] for i in r.indicators} == {"phone", "email"}


# ---------------------------------------------------------------- attack shapes
def _scam_session():
    lines = ["this is the Microsoft security department", "download anydesk so i can access your screen",
             "do not hang up, stay on the line", "read me the routing number and account number",
             "we overpaid you by mistake, send the difference back", "go to the bitcoin ATM",
             "don't tell your family"]
    ev = [{"t": 0, "kind": "search", "query": "microsoft support phone number"},
          {"t": 120, "kind": "call", "direction": "out"}]
    ev += [{"t": 130 + i * 30, "kind": "transcript", "text": redact(l).text} for i, l in enumerate(lines)]
    ev += [{"t": 400, "kind": "download", "name": "AnyDesk.exe"},
           {"t": 430, "kind": "process", "name": "anydesk.exe", "parent": "chrome.exe", "signed": False},
           {"t": 500, "kind": "nav", "domain": "regions.com", "category": "bank"},
           {"t": 520, "kind": "field_focus", "field": "password"}]
    return ev


def test_attackshape_tags_full_tech_support_scam():
    s = attackshape.analyze_session(_scam_session())
    assert s.level == "danger" and s.score == 100
    for t in ("impersonated_tech_support", "remote_tool_requested", "instructed_stay_on_line",
              "asked_routing_number", "refund_overpayment", "mentioned_bitcoin_atm", "secrecy",
              "support_number_search", "search_call_download_chain", "remote_tool_unsigned",
              "remote_spawned_by_browser", "bank_site_during_remote", "credential_field_during_remote"):
        assert t in s.tags, t
    assert s.sequence.startswith("S>C>D>P>N>F")
    assert all(t in attackshape.TAGS for t in s.tags)


def test_attackshape_quiet_on_normal_day():
    ev = [{"t": 0, "kind": "nav", "domain": "regions.com", "category": "bank"},
          {"t": 10, "kind": "field_focus", "field": "password"},
          {"t": 300, "kind": "process", "name": "teams.exe", "parent": "explorer.exe", "signed": True},
          {"t": 400, "kind": "transcript", "text": "hey mom, dinner at six?"}]
    s = attackshape.analyze_session(ev)
    assert s.level == "clear" and s.tags == {}


# ---------------------------------------------------------------- sealed envelopes
def test_sealed_roundtrip_and_wrong_key():
    priv, pub = sealed.generate_keypair()
    other, _ = sealed.generate_keypair()
    blob = sealed.seal(pub, b"redacted session")
    assert sealed.is_envelope(blob) and sealed.open_sealed(priv, blob) == b"redacted session"
    assert sealed.seal(pub, b"x") != sealed.seal(pub, b"x")      # fresh ephemeral key every time
    with pytest.raises(sealed.SealError):
        sealed.open_sealed(other, blob)
    with pytest.raises(sealed.SealError):
        sealed.open_sealed(priv, blob[:-1] + bytes([blob[-1] ^ 1]))


# ---------------------------------------------------------------- clusters
def test_clusters_link_operations_and_ignore_victim_numbers():
    cs = ClusterStore(sqlite3.connect(":memory:"))
    cs.add_observation("house-a", [{"kind": "domain", "value": "microsoft-helpdesk-247.top"},
                                   {"kind": "phone", "value": "(256) 555-0199"}, {"kind": "tool", "value": "anydesk"}])
    cs.add_observation("house-b", [{"kind": "domain", "value": "ms-support-fix.xyz"},
                                   {"kind": "phone", "value": "2565550199"}])
    cs.add_observation("house-c", [{"kind": "domain", "value": "paypal-refund-center.online"},
                                   {"kind": "phone", "value": "2565550122"}])         # victim's own number, once
    assert cs.rebuild() == 1
    c = cs.list_clusters()[0]
    assert c["kinds"]["domain"] == 2 and c["kinds"]["phone"] == 1
    assert cs.predict([{"kind": "domain", "value": "ms-support-fix.xyz"}])["cluster_id"] == c["id"]
    assert cs.predict([{"kind": "domain", "value": "paypal-refund-center.online"}]) is None
    assert cs.predict([{"kind": "phone", "value": "2565550122"}]) is None            # phones never predict alone
    rep = cs.report(c["id"], "ic3", {"name": "test"})
    assert rep["affected_households"] == 2 and "+12565550199" in rep["phone_numbers"]
    assert "Abuse report" in cs.report(c["id"], "abuse")
    assert normalize("phone", "256-555-0199") == "+12565550199" and normalize("domain", "Bad Host") is None
    assert template_hash("<html><body><form><input></form></body></html>") == template_hash("<HTML><body><FORM><input></form></body></html>")


# ---------------------------------------------------------------- ingest through the real app
@pytest.fixture
def real(tmp_path, monkeypatch):
    priv, pub = sealed.generate_keypair()
    monkeypatch.setenv("ANALYSIS_PUBLIC_KEY", pub)
    from tests.test_api import client as _c
    c, db = _c.__wrapped__(tmp_path)
    return c, db, priv, pub


def test_ingest_end_to_end(real):
    c, db, priv, pub = real
    from tests.test_api import login
    login(c)
    tok = c.post("/api/devices/tokens", json={"name": "Dad PC", "kind": "agent"}).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}
    assert c.get("/api/ingest/pubkey", headers=h).json()["fingerprint"] == sealed.fingerprint(pub)

    shape = attackshape.analyze_session(_scam_session()).to_dict()
    env = sealed.seal(pub, json.dumps({"events": "redacted"}).encode())
    body = {"household": "house-abc123", "kind": "desktop", "tags": shape["tags"], "sequence": shape["sequence"],
            "score": shape["score"], "indicators": [{"kind": "domain", "value": "microsoft-helpdesk-247.top"},
                                                    {"kind": "crypto", "value": "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq"},
                                                    {"kind": "tool", "value": "anydesk"}],
            "envelope": base64.b64encode(env).decode(), "envelope_fp": sealed.fingerprint(pub)}
    r = c.post("/api/ingest/session", json=body, headers=h)
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]

    # closed vocabulary: unknown tags and junk envelopes are refused
    assert c.post("/api/ingest/session", json={**body, "tags": ["free text here"]}, headers=h).status_code == 422
    assert c.post("/api/ingest/session", json={**body, "envelope": base64.b64encode(b"plain").decode()}, headers=h).status_code == 400
    # a second session sharing the payout wallet + a new domain joins the same operation
    # (the tool name alone never links: every AnyDesk scam is not one operation)
    body2 = {**body, "household": "house-def456", "envelope": None,
             "indicators": [{"kind": "domain", "value": "ms-support-fix.xyz"}, {"kind": "tool", "value": "anydesk"},
                            {"kind": "crypto", "value": "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq"}]}
    r2 = c.post("/api/ingest/session", json=body2, headers=h).json()
    assert r2["cluster"] and r2["cluster"]["cluster_id"] >= 1
    only_tool = {**body, "household": "house-ghi789", "envelope": None,
                 "indicators": [{"kind": "domain", "value": "unrelated-anydesk-site.example"}, {"kind": "tool", "value": "anydesk"}]}
    assert c.post("/api/ingest/session", json=only_tool, headers=h).json()["cluster"] is None

    # no route ever returns the envelope; the dashboard sees counts, tags, clusters
    assert c.get(f"/api/ingest/session/{sid}").status_code in (404, 405, 401)
    ov = c.get("/api/center/overview").json()
    # the household pseudonym is derived on the server: one box, one household, whatever clients claim
    assert ov["sessions"] == 3 and ov["households"] == 1 and ov["envelopes_held"] == 1
    assert any(t["tag"] == "bank_site_during_remote" for t in ov["tags"])
    assert ov["clusters"]["total"] == 1 and ov["analysis_key"] == sealed.fingerprint(pub)

    # predictive block: the clustered domain now holds through the extension path
    v = c.post("/api/ext/check", json={"url": "https://ms-support-fix.xyz/help"}, headers=h).json()
    assert v["action"] == "hold" and v["category"] == "known_threat"

    # takedown reports + audit trail
    cid = ov["clusters"]["recent"][0]["id"]
    assert c.get(f"/api/clusters/{cid}/report?format=ic3").json()["affected_households"] == 1
    assert c.get(f"/api/clusters/{cid}/report?format=abuse").text.startswith("Subject:")
    assert c.post(f"/api/clusters/{cid}/status", json={"status": "reported", "notes": "sent to IC3"}).status_code == 200
    acts = {a["action"] for a in c.get("/api/audit").json()["audit"]}
    assert {"export_ic3", "export_abuse", "status_reported"} <= acts

    # corpus + pattern uploads round-trip
    assert c.post("/api/admin/corpus", json={"run_id": "r1", "metrics": {"fpr": 0.004, "recall": 0.91}}).status_code == 200
    assert c.get("/api/center/overview").json()["corpus"]["metrics"]["fpr"] == 0.004
    assert c.get("/api/center/signals?url=https://paypal-secure-login.com/&online=false").json()["score"] >= 40
    assert c.get("/center").status_code == 200

    # analysis side opens what the server cannot
    row = db.conn.execute("SELECT envelope FROM sessions WHERE id=?", (sid,)).fetchone()
    assert json.loads(sealed.open_sealed(priv, row[0]))["events"] == "redacted"


def test_ingest_requires_client_cert_when_configured(real, monkeypatch, tmp_path):
    monkeypatch.setenv("INGEST_REQUIRE_CLIENT_CERT", "1")
    from tests.test_api import client as _c, login
    c, db = _c.__wrapped__(tmp_path)
    login(c)
    tok = c.post("/api/devices/tokens", json={"name": "PC", "kind": "agent"}).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}
    body = {"household": "house-abc123", "kind": "desktop", "tags": [], "score": 0}
    assert c.post("/api/ingest/session", json=body, headers=h).status_code == 403
    assert c.post("/api/ingest/session", json=body, headers={**h, "X-Client-Cert-CN": "CN=moms-pc"}).status_code == 200


# ---------------------------------------------------------------- accounts, onboarding, billing
def test_accounts_onboarding_flow(tmp_path):
    from tests.test_api import client as _c
    c, db = _c.__wrapped__(tmp_path)
    assert c.get("/api/accounts/me").status_code == 401
    assert c.get("/onboard").status_code == 200
    signup = {"household_name": "The Matthews", "name": "Ben", "email": "ben@example.com", "password": "correct horse battery"}
    # creating a household is an admin action: an owner session is worth the admin password afterwards
    assert c.post("/api/accounts/signup", json=signup).status_code == 403
    from tests.test_api import login
    login(c)
    r = c.post("/api/accounts/signup", json=signup)
    assert r.status_code == 200 and r.json()["next"] == "plan"
    c.cookies.delete("guardian_session")                       # from here on, only the account session
    assert c.post("/api/accounts/signup", json={"household_name": "x", "email": "ben@example.com", "password": "correct horse battery"}).status_code == 409
    me = c.get("/api/accounts/me").json()
    assert me["user"]["role"] == "owner" and me["household"]["plan"] == "free" and me["limits"]["devices"] == 1
    # self-hosted billing: plan just applies
    assert c.post("/api/billing/checkout", json={"plan": "family"}).json()["self_hosted"] is True
    me = c.get("/api/accounts/me").json()
    assert me["household"]["plan"] == "family" and me["limits"]["devices"] == 6 and me["household"]["step"] == "plan"
    # owner session is as good as the admin password on protected routes
    assert c.get("/api/overview").status_code == 200
    tok = c.post("/api/devices/tokens", json={"name": "Mom's iPhone", "kind": "phone"})
    assert tok.status_code == 200
    assert c.get("/api/qr", params={"data": "x"}).headers["content-type"] == "image/png"
    assert "dnsSettings" in c.get("/api/profile/ios").text
    # trusted contact + invite
    assert c.post("/api/accounts/contact", json={"name": "Ben", "ntfy_topic": "matthews-guardian"}).status_code == 200
    inv = c.post("/api/accounts/invite", json={"role": "member", "name": "Mom"}).json()
    assert inv["code"] and "/onboard?invite=" in inv["url"]
    c2 = type(c)(c.app)
    assert c2.post("/api/accounts/accept", json={"code": inv["code"], "email": "mom@example.com", "password": "another long password"}).json()["role"] == "member"
    assert c2.post("/api/accounts/accept", json={"code": inv["code"], "email": "x@example.com", "password": "another long password"}).status_code == 404
    assert c2.get("/api/overview").status_code == 401                    # members don't get the admin view
    assert c2.post("/api/accounts/invite", json={"role": "member", "name": "x"}).status_code == 403
    me2 = c2.get("/api/accounts/me").json()
    assert me2["household"]["name"] == "The Matthews" and len(me2["members"]) == 2
    # steps only move forward
    assert c.post("/api/accounts/step", json={"step": "dns"}).json()["step"] == "dns"
    assert c.post("/api/accounts/step", json={"step": "plan"}).json()["step"] == "dns"
    assert c.post("/api/accounts/logout").status_code == 200
    assert c.get("/api/accounts/me").status_code == 401
    assert c.post("/api/accounts/login", json={"email": "ben@example.com", "password": "wrong password!!"}).status_code == 401
    assert c.post("/api/accounts/login", json={"email": "ben@example.com", "password": "correct horse battery"}).status_code == 200


def test_stripe_webhook_signature_and_replay(tmp_path, monkeypatch):
    import hmac as _h, hashlib as _hl, json as _j, time as _t
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test")
    from tests.test_api import client as _c, login
    c, db = _c.__wrapped__(tmp_path)
    login(c)
    c.post("/api/accounts/signup", json={"household_name": "H", "email": "o@example.com", "password": "correct horse battery"})
    hid = c.get("/api/accounts/me").json()["household"]["id"]
    ev = {"id": "evt_1", "type": "checkout.session.completed", "data": {"object": {"customer": "cus_1", "subscription": "sub_1",
          "metadata": {"household_id": str(hid), "plan": "plus"}}}}
    body = _j.dumps(ev).encode()
    t = str(int(_t.time()))
    sig = _h.new(b"whsec_test", f"{t}.".encode() + body, _hl.sha256).hexdigest()
    assert c.post("/api/billing/webhook", content=body, headers={"stripe-signature": f"t={t},v1=deadbeef"}).status_code == 400
    assert c.post("/api/billing/webhook", content=body, headers={"stripe-signature": f"t={t},v1={sig}"}).json() == {"ok": True}
    assert c.get("/api/accounts/me").json()["household"]["plan"] == "plus"
    assert c.post("/api/billing/webhook", content=body, headers={"stripe-signature": f"t={t},v1={sig}"}).json()["replay"] is True
    ev2 = {"id": "evt_2", "type": "customer.subscription.deleted", "data": {"object": {"customer": "cus_1"}}}
    b2 = _j.dumps(ev2).encode(); s2 = _h.new(b"whsec_test", f"{t}.".encode() + b2, _hl.sha256).hexdigest()
    c.post("/api/billing/webhook", content=b2, headers={"stripe-signature": f"t={t},v1={s2}"})
    me = c.get("/api/accounts/me").json()["household"]
    assert me["plan"] == "free" and me["plan_status"] == "canceled"


# ---------------------------------------------------------------- partner feed
def test_partner_feed_rpz_json_check_and_keys(real):
    c, db, priv, pub = real
    from tests.test_api import login
    login(c)
    assert c.get("/api/partner/feed.rpz").status_code == 401
    k = c.post("/api/partner/keys", json={"name": "Redstone FCU pilot", "tier": "pilot", "rate_per_min": 5}).json()
    h = {"X-Partner-Key": k["key"]}
    # seed: a cached verdict above threshold, a household override (must NOT leak), and a cluster
    db.verdict_put("secure-paypal-login.com", 95, "credential_harvest", ["fake sign-in"], "deep", 3600)
    db.verdict_put("lowscore.example", 30, None, [], "quick", 3600)
    db.add_override("my-private-block.example", "block", None, None)
    tok = c.post("/api/devices/tokens", json={"name": "PC", "kind": "agent"}).json()["token"]
    for dom in ("ms-support-fix.xyz", "ms-support-fix-2.xyz"):
        c.post("/api/ingest/session", json={"household": "house-aaaaaaa", "kind": "desktop", "tags": [], "score": 80,
               "indicators": [{"kind": "domain", "value": dom}, {"kind": "tool", "value": "anydesk"},
                              {"kind": "crypto", "value": "0x52908400098527886E0F7030069857D2E4169EE7"}]},
               headers={"Authorization": f"Bearer {tok}"})
    rpz = c.get("/api/partner/feed.rpz", headers=h).text
    assert "secure-paypal-login.com CNAME" in rpz and "*.secure-paypal-login.com CNAME" in rpz
    assert "ms-support-fix.xyz CNAME home.example.net." in rpz          # hold -> friendly page
    assert "lowscore.example" not in rpz and "my-private-block.example" not in rpz
    j = c.get("/api/partner/feed.json", headers=h).json()
    doms = {d["domain"]: d for d in j["domains"]}
    assert doms["secure-paypal-login.com"]["action"] == "hold" and doms["ms-support-fix.xyz"]["cluster"]
    r = c.post("/api/partner/check", json={"domains": ["https://www.secure-paypal-login.com/x", "wikipedia.org", "ms-support-fix.xyz"]}, headers=h).json()
    assert [x["action"] for x in r["results"]] == ["hold", "allow", "hold"]
    assert c.get("/api/partner/clusters", headers=h).json()["clusters"][0]["indicators"]
    c.post("/api/admin/corpus", json={"run_id": "r9", "metrics": {"recall": 0.9, "fpr": 0.003}})
    st = c.get("/api/partner/stats", headers=h).json()
    assert st["accuracy"]["false_positive_rate"] == 0.003 and st["feed"]["domains"] >= 2
    # rate limit (5/min) and revoke
    codes = [c.get("/api/partner/feed.txt", headers=h).status_code for _ in range(3)]
    assert 429 in codes
    ks = c.get("/api/partner/keys").json()["keys"]
    assert ks[0]["pulls_7d"] >= 4
    c.delete(f"/api/partner/keys/{k['id']}")
    assert c.get("/api/partner/feed.txt", headers=h).status_code == 401
