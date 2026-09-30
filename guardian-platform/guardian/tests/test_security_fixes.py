"""Regression tests for the security review (2026-09-30): the things that were open before."""
import base64
import json

import pytest
from dnslib import DNSRecord, QTYPE

from guardian.dns_server import DNSHandler
from guardian import domains
from guardian.heuristics import analyze_hostname
from guardian.guardian_addons.clusters import ClusterStore, normalize


def _app(tmp_path):
    from tests.test_api import client as _c
    return _c.__wrapped__(tmp_path)


def test_signup_needs_admin_session(tmp_path):
    c, db = _app(tmp_path)
    body = {"household_name": "H", "email": "o@example.com", "password": "correct horse battery"}
    assert c.post("/api/accounts/signup", json=body).status_code == 403
    assert c.get("/api/overview").status_code == 401


def test_open_signup_mode_never_grants_admin(tmp_path, monkeypatch):
    monkeypatch.setenv("ACCOUNTS_OPEN_SIGNUP", "1")
    c, db = _app(tmp_path)
    body = {"household_name": "H", "email": "o@example.com", "password": "correct horse battery"}
    assert c.post("/api/accounts/signup", json=body).status_code == 200
    assert c.get("/api/accounts/me").status_code == 200
    assert c.get("/api/overview").status_code == 401           # owner session is not the admin password here


def test_account_login_is_rate_limited(tmp_path):
    from tests.test_api import login
    c, db = _app(tmp_path)
    login(c)
    c.post("/api/accounts/signup", json={"household_name": "H", "email": "o@example.com", "password": "correct horse battery"})
    c.cookies.clear()
    codes = [c.post("/api/accounts/login", json={"email": "o@example.com", "password": "wrong password!"}).status_code for _ in range(7)]
    assert 429 in codes


def test_webhook_refused_without_secret(tmp_path, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET", raising=False)
    c, db = _app(tmp_path)
    ev = {"type": "customer.subscription.deleted", "data": {"object": {"metadata": {"household_id": "1"}}}}
    assert c.post("/api/billing/webhook", json=ev).status_code == 503


def test_doh_is_not_an_open_resolver(tmp_path):
    from tests.test_api import login
    c, db = _app(tmp_path)
    q = bytes(DNSRecord.question("secure-paypal-login.com", "A").pack())
    b64 = base64.urlsafe_b64encode(q).decode().rstrip("=")
    # TestClient's client address is not in any private net: refused without a device token
    assert c.get(f"/dns-query?dns={b64}").status_code == 403
    assert c.post("/dns-query", content=q, headers={"content-type": "application/dns-message"}).status_code == 403
    assert c.get(f"/dns-query/gd_notatoken?dns={b64}").status_code == 401
    # with a linked device's token the query runs as that device through the real handler
    login(c)
    tok = c.post("/api/devices/tokens", json={"name": "Mom iPhone", "kind": "phone"}).json()["token"]
    c.post("/api/overrides", json={"domain": "secure-paypal-login.com", "action": "block"})
    # wire a handler the way main.py does
    from guardian.pipeline import DeviceRegistry
    from tests.test_api import Settings
    s = Settings(data_dir=tmp_path, offline=True, admin_password="correct horse", session_secret="x" * 64, wg_enabled=False)
    detector = _detector_of(c)
    c.app.state.dns_handler = DNSHandler(s, detector, DeviceRegistry(db, s), db)
    r = c.get(f"/dns-query/{tok}?dns={b64}")
    assert r.status_code == 200
    reply = DNSRecord.parse(r.content)
    assert str(reply.rr[0].rdata) == "0.0.0.0"


def _detector_of(c):
    # the detector is closed over by the routes; reach it through the app's check helper
    for route in c.app.routes:
        fn = getattr(route, "endpoint", None)
        if fn and fn.__name__ == "check":
            return fn.__closure__[0].cell_contents.detector if fn.__closure__ else None
    raise AssertionError("no check route")


def test_household_is_derived_on_the_server(tmp_path):
    from tests.test_api import login
    c, db = _app(tmp_path)
    login(c)
    tok = c.post("/api/devices/tokens", json={"name": "PC", "kind": "agent"}).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}
    for hh in ("house-aaaaaaa", "house-bbbbbbb", "house-ccccccc"):
        r = c.post("/api/ingest/session", json={"household": hh, "kind": "desktop", "tags": [], "score": 10,
                   "indicators": [{"kind": "phone", "value": "2565550199"}]}, headers=h)
        assert r.status_code == 200
    ov = c.get("/api/center/overview").json()
    assert ov["households"] == 1
    # three claimed households did not make a phone number an attacker indicator
    assert c.app.state.clusters.predict([{"kind": "phone", "value": "2565550199"}]) is None
    assert ov["clusters"]["total"] == 0


def test_events_body_rejects_junk_values(tmp_path):
    from tests.test_api import login
    c, db = _app(tmp_path)
    login(c)
    tok = c.post("/api/devices/tokens", json={"name": "PC", "kind": "extension"}).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}
    events = [{"kind": "nav", "domain": {"nested": "object"}, "t": [1, 2, 3], "signer": None, "query": "x" * 5000}]
    r = c.post("/api/ingest/events", json={"household": "house-1837-abc", "kind": "browser", "events": events}, headers=h)
    assert r.status_code == 200


def test_client_cert_header_must_be_a_dn(tmp_path, monkeypatch):
    monkeypatch.setenv("INGEST_REQUIRE_CLIENT_CERT", "1")
    from tests.test_api import login
    c, db = _app(tmp_path)
    login(c)
    tok = c.post("/api/devices/tokens", json={"name": "PC", "kind": "agent"}).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}
    body = {"household": "house-abc123", "kind": "desktop", "tags": [], "score": 0}
    # Caddy leaves the placeholder unexpanded when no certificate was presented
    assert c.post("/api/ingest/session", json=body, headers={**h, "X-Client-Cert-CN": "{http.request.tls.client.subject}"}).status_code == 403
    assert c.post("/api/ingest/session", json=body, headers={**h, "X-Client-Cert-CN": "CN=moms-pc,O=Guardian devices"}).status_code == 200


def test_tool_and_path_never_link_operations():
    cs = ClusterStore(__import__("sqlite3").connect(":memory:"))
    cs.add_observation("a", [{"kind": "domain", "value": "one.example"}, {"kind": "tool", "value": "anydesk"}])
    cs.add_observation("b", [{"kind": "domain", "value": "two.example"}, {"kind": "tool", "value": "anydesk"}, {"kind": "path", "value": "/login"}])
    cs.add_observation("c", [{"kind": "domain", "value": "three.example"}, {"kind": "path", "value": "/login"}])
    assert cs.rebuild() == 0
    assert cs.predict([{"kind": "tool", "value": "anydesk"}]) is None
    cs.add_observation("d", [{"kind": "domain", "value": "two.example"}, {"kind": "ip", "value": "203.0.113.9"}])
    cs.add_observation("e", [{"kind": "domain", "value": "four.example"}, {"kind": "ip", "value": "203.0.113.9"}])
    assert cs.rebuild() == 1
    assert cs.predict([{"kind": "domain", "value": "four.example"}])["cluster_id"] == cs.list_clusters()[0]["id"]


def test_cluster_merge_drops_ghost_rows():
    cs = ClusterStore(__import__("sqlite3").connect(":memory:"))
    cs.add_observation("a", [{"kind": "domain", "value": "a1.example"}, {"kind": "ip", "value": "203.0.113.1"}])
    cs.add_observation("b", [{"kind": "domain", "value": "b1.example"}, {"kind": "ip", "value": "203.0.113.2"}])
    assert cs.rebuild() == 2
    cs.add_observation("c", [{"kind": "ip", "value": "203.0.113.1"}, {"kind": "ip", "value": "203.0.113.2"}])
    assert cs.rebuild() == 1
    assert len(cs.list_clusters()) == 1
    assert cs.report(cs.list_clusters()[0]["id"], "ic3", {}) is not None


def test_ip_indicator_validation():
    assert normalize("ip", "abc") is None and normalize("ip", "fee") is None
    assert normalize("ip", "2001:db8::1") == "2001:db8::1" and normalize("ip", "203.0.113.9") == "203.0.113.9"


def test_brand_on_free_cctld_is_not_official():
    assert analyze_hostname("paypal.tk").score >= 25
    assert analyze_hostname("secure-login.paypal.tk").category == "impersonation"
    assert analyze_hostname("paypal.de").score == 0


def test_unknown_tld_is_still_evaluated():
    assert domains.should_skip("evil.example.newgtldxyz") is False
    assert domains.registered_domain("evil.example.newgtldxyz") == "example.newgtldxyz"
    assert domains.should_skip("printer.local") is True
    assert domains.should_skip("nodots") is True


def test_feed_listing_beats_stale_cached_verdict(tmp_path):
    from tests.test_api import login
    c, db = _app(tmp_path)
    det = _detector_of(c)
    db.verdict_put("newly-listed.example", 5, None, [], "deep", 86400)
    det.feeds.bad_hosts.add("newly-listed.example")
    det.feeds.bad_source["newly-listed.example"] = "urlhaus"
    import asyncio
    a = asyncio.run(det.assess("newly-listed.example"))
    assert a.score == 100 and a.category == "known_threat"


def test_decided_holds_cannot_be_reapproved(tmp_path):
    from tests.test_api import login
    c, db = _app(tmp_path)
    login(c)
    eid = db.add_event(None, "Unknown device (1.2.3.4)", "x.example", "x.example", "credential_harvest", 80, ["r"], "pending")
    assert c.post(f"/api/events/{eid}/deny").status_code == 200
    assert c.post(f"/api/events/{eid}/approve", json={"duration": "always"}).status_code == 409
    eid2 = db.add_event(None, "Unknown device (1.2.3.4)", "y.example", "y.example", "credential_harvest", 80, ["r"], "pending")
    assert c.post(f"/api/events/{eid2}/approve", json={"duration": "always"}).status_code == 200
    row = db.rows("SELECT expires_at FROM overrides WHERE domain='y.example'")[0]
    assert row["expires_at"] is not None                        # unknown device: never a permanent household-wide allow
