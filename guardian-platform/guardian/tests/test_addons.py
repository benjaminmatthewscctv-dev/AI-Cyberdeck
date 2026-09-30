import sqlite3
import pytest
from fastapi import FastAPI, Depends, HTTPException, Header
from fastapi.testclient import TestClient
from guardian.guardian_addons import mount_addons, analyze
from guardian.guardian_addons.cues import CallState


# ---------------- cue engine
def test_clean_call_stays_clear():
    s = analyze("Hi Mom, just checking in. Want to do lunch Sunday? Love you.")
    assert s["level"] == "clear" and s["score"] == 0


def test_irs_gift_card_is_danger():
    s = analyze("This is the IRS. You owe back taxes and there is a warrant. "
                "Go to Walmart and buy gift cards right now and read me the numbers. Do not tell anyone.")
    assert s["level"] == "danger"
    keys = {c["key"] for c in s["cues"]}
    assert {"gov_impersonation", "payment_odd", "urgency", "secrecy", "combo"} <= keys


def test_tech_support_remote_access_combo():
    s = analyze("Hello, Microsoft support here, we detected a virus on your computer. "
                "Please download AnyDesk so I can fix it.")
    assert s["score"] >= 75
    assert any(c["key"] == "combo" for c in s["cues"])


def test_rolling_state_dedupes_and_caps():
    st = CallState()
    st.feed("act right now")
    first = st.score
    st.feed("act right now")            # same evidence, no double count
    assert st.score == first
    st.feed("this is your final notice, pay immediately, within 10 minutes")
    assert st.hits["urgency"] <= 24       # capped


def test_bank_never_asks_for_code():
    s = analyze("This is Chase fraud department, there is suspicious activity. "
                "I'm sending a 6 digit code, please read me the code to verify.")
    assert s["level"] in ("warning", "danger")
    assert "Bank asking for your code or PIN" in [c["label"] for c in s["cues"]]


# ---------------- API
class FakeDB:
    def __init__(self, conn):
        self.conn = conn
        self.events = []
    def add_event(self, *a):
        self.events.append(a)


class Ctx:
    def __init__(self, conn):
        self.db = FakeDB(conn)


@pytest.fixture
def client():
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.execute("CREATE TABLE overrides (domain TEXT, action TEXT, device_id INTEGER, expires_at REAL)")
    conn.execute("INSERT INTO overrides VALUES ('bad.example','block',NULL,NULL)")
    ctx = Ctx(conn)
    app = FastAPI()
    def require_auth(x_admin: str | None = Header(default=None)):
        if x_admin != "yes":
            raise HTTPException(401)
    sent = []
    async def check_site(url):
        if "paypal-login" in url:
            return {"score": 88, "action": "block", "category": "credential_harvest", "reasons": ["Fake sign-in"]}
        return {"score": 2, "action": "allow", "category": "", "reasons": []}
    mount_addons(app, ctx, require_auth=require_auth, check_site=check_site,
                 notify=lambda t, m: sent.append(m))
    c = TestClient(app)
    r = c.post("/api/devices/tokens", json={"name": "Mom's phone", "kind": "phone"}, headers={"x-admin": "yes"})
    assert r.status_code == 200
    return c, r.json()["token"], ctx, sent


def test_token_required(client):
    c, tok, ctx, sent = client
    assert c.post("/api/ext/check", json={"url": "https://x.example"}).status_code == 401
    assert c.post("/api/devices/tokens", json={"name": "x", "kind": "phone"}).status_code == 401


def test_ext_check_block_has_page(client):
    c, tok, ctx, sent = client
    h = {"Authorization": f"Bearer {tok}"}
    r = c.post("/api/ext/check", json={"url": "https://secure-paypal-login.com/a"}, headers=h).json()
    assert r["action"] == "block" and r["page"]["headline"].startswith("This page is pretending")
    r = c.post("/api/ext/check", json={"url": "https://example.com"}, headers=h).json()
    assert r["action"] == "allow" and "page" not in r


def test_ext_report_hard_signal_holds_and_notifies(client):
    c, tok, ctx, sent = client
    h = {"Authorization": f"Bearer {tok}"}
    r = c.post("/api/ext/report", json={"url": "https://login-help.example/x",
                                         "signals": ["password_form_offdomain"]}, headers=h).json()
    assert r["held"] and ctx.db.events and sent and "held" in sent[0]


def test_policy_lists_overrides(client):
    c, tok, ctx, sent = client
    r = c.get("/api/ext/policy", headers={"Authorization": f"Bearer {tok}"}).json()
    assert "bad.example" in r["block"]


def test_caller_report_and_lookup(client):
    c, tok, ctx, sent = client
    h = {"Authorization": f"Bearer {tok}"}
    assert c.get("/api/calls/lookup", params={"number": "256-555-0100"}, headers=h).json()["category"] == "unknown"
    c.post("/api/calls/report", json={"number": "(256) 555-0100", "category": "scam", "score": 90}, headers=h)
    r = c.get("/api/calls/lookup", params={"number": "+12565550100"}, headers=h).json()
    assert r["category"] == "scam" and r["reports"] == 1


def test_live_analyze_rolls_per_call(client):
    c, tok, ctx, sent = client
    h = {"Authorization": f"Bearer {tok}"}
    a = c.post("/api/calls/analyze", json={"call_id": "call-1", "text": "this is medicare calling"}, headers=h).json()
    assert a["level"] in ("clear", "caution") and a["new_cues"]
    b = c.post("/api/calls/analyze", json={"call_id": "call-1", "text": "buy gift cards and don't hang up"}, headers=h).json()
    assert b["score"] > a["score"] and b["level"] == "danger"
    other = c.post("/api/calls/analyze", json={"call_id": "call-2", "text": "hello"}, headers=h).json()
    assert other["score"] == 0


def test_escalate_notifies_without_number(client):
    c, tok, ctx, sent = client
    h = {"Authorization": f"Bearer {tok}"}
    r = c.post("/api/calls/escalate", json={"call_id": "call-9", "number": "2565550111", "score": 90,
                                            "summary": "Gift cards for the IRS"}, headers=h).json()
    assert r["level"] == "danger"
    assert "2565550111" not in sent[-1] and "Mom's phone" in sent[-1]
    assert c.get("/api/calls/lookup", params={"number": "2565550111"}, headers=h).json()["category"] == "scam"


# ---------------- integration with the real app
@pytest.fixture
def client_real(tmp_path):
    from tests.test_api import client as _c
    return _c.__wrapped__(tmp_path)


def test_addons_mount_on_real_app(client_real):
    """Real create_app: token minted via the dashboard session, check_site goes through the detector, DoH route exists."""
    c, db = client_real
    from tests.test_api import login
    login(c)
    r = c.post("/api/devices/tokens", json={"name": "Mom Chrome", "kind": "extension"})
    assert r.status_code == 200
    tok = r.json()["token"]
    h = {"Authorization": f"Bearer {tok}"}
    v = c.post("/api/ext/check", json={"url": "https://secure-paypal-login.com/verify"}, headers=h).json()
    assert v["action"] in ("hold", "block", "warn") and v["score"] >= 50
    ok = c.post("/api/ext/check", json={"url": "https://www.wikipedia.org"}, headers=h).json()
    assert ok["action"] == "allow"
    assert c.get("/api/ext/policy", headers=h).json()["ttl"] == 900
    assert c.get("/dns-query").status_code == 400          # route mounted, empty query rejected
