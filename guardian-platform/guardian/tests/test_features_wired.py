"""The everyday-features pack wired into the real app (real token store, caller store, check_site)."""
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from guardian.api import Context, create_app
from guardian.config import Settings
from guardian.db import DB
from guardian.feeds import FeedStore
from guardian.llm import LLMJudge
from guardian.notify import Notifier
from guardian.pipeline import Detector, DeviceRegistry
from guardian.wireguard import WireGuardManager


@pytest.fixture
def client(tmp_path):
    s = Settings(data_dir=Path(tmp_path), offline=True, admin_password="correct horse",
                 session_secret="x" * 64, public_host="home.example.net", lan_subnets="192.168.1.0/24",
                 wg_enabled=False, testing_phase=True)
    db = DB(":memory:")
    http = httpx.AsyncClient()
    feeds = FeedStore(s)
    notifier = Notifier(s, http)
    det = Detector(s, db, feeds, notifier, http, http, LLMJudge(s, http))
    app = create_app(Context(s, db, det, DeviceRegistry(db, s), WireGuardManager(s, db), feeds, notifier))
    return TestClient(app)


def phone(c, name="Mom's phone"):
    assert c.post("/api/login", json={"password": "correct horse"}).status_code == 200
    tok = c.post("/api/devices/tokens", json={"name": name, "kind": "phone"}).json()["token"]
    return {"authorization": f"Bearer {tok}"}


def test_feature_routes_require_a_linked_device(client):
    assert client.post("/api/f/check", json={"content": "hi"}).status_code == 401
    assert client.get("/api/f/pay/questions", headers={"authorization": "Bearer gd_nope"}).status_code == 401


def test_check_is_legit(client):
    h = phone(client)
    # a classic gift-card + code scam scores high from rules alone (no AI node configured)
    r = client.post("/api/f/check", headers=h, json={
        "content": "IRS: your account is suspended. Pay with an Apple gift card and send the code now."}).json()
    assert r["level"] == "scam_likely" and r["score"] >= 70 and r["reasons"]
    ok = client.post("/api/f/check", headers=h, json={"content": "running late, see you at 6"}).json()
    assert ok["level"] == "looks_ok"


def test_payment_pause(client):
    h = phone(client)
    q = client.get("/api/f/pay/questions", headers=h).json()
    assert q["questions"] and "gift_card" in q["methods"]
    a = client.post("/api/f/pay/assess", headers=h, json={
        "answers": {"protect_money": True, "rushed": True}, "method": "gift_card", "amount": "1000_4999"}).json()
    assert a["decision"] == "stop" and a["notify_contact"] is True


def test_safeword_set_and_verify(client):
    h = phone(client)
    assert client.get("/api/f/safeword", headers=h).json()["set"] is False
    # setting requires the dashboard session
    client.post("/api/login", json={"password": "correct horse"})
    assert client.post("/api/f/safeword", json={"household": "home", "word": "purple tractor"}).json()["ok"]
    assert client.get("/api/f/safeword", headers=h).json()["set"] is True
    assert client.post("/api/f/safeword/verify", headers=h, json={"word": "purple tractor"}).json()["match"] is True
    assert client.post("/api/f/safeword/verify", headers=h, json={"word": "wrong"}).json()["match"] is False


def test_habits_sequence_alert_and_family_page(client):
    h = phone(client)
    # unknown call, then a gift-card visit within the window: the strongest scam signal, fires from day one
    r = client.post("/api/f/events", headers=h, json={"events": [{"kind": "call_unknown"}, {"kind": "gift_card"}]}).json()
    assert r["anomalies"] and r["anomalies"][0]["score"] >= 50
    # the family dashboard (session auth) now shows this device with the anomaly
    client.post("/api/login", json={"password": "correct horse"})
    fam = client.get("/api/f/family").json()
    assert fam["members"] and any(m["anomalies"] for m in fam["members"])
    assert client.get("/family").status_code == 200


def test_recovery_checklist(client):
    h = phone(client)
    opts = client.get("/api/f/recovery/options", headers=h).json()["options"]
    assert any(o["id"] == "paid_gift_card" for o in opts)
    plan = client.post("/api/f/recovery", headers=h, json={"picks": ["paid_gift_card"]}).json()
    steps = [s["id"] for s in plan["steps"]]
    assert "gift_card_issuer" in steps and plan["steps"][0]["urgent"]


def test_ai_status_reports_rules_only(client):
    client.post("/api/login", json={"password": "correct horse"})
    st = client.get("/api/f/ai/status").json()
    assert st["configured"] is False and st["online"] is False       # no AI node set: rules-only, by design
