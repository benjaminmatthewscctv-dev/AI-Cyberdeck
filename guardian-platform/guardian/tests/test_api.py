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
                 wg_enabled=False, testing_phase=True)   # the suite exercises the testing-phase (http peers)
    db = DB(":memory:")
    http = httpx.AsyncClient()
    feeds = FeedStore(s)
    notifier = Notifier(s, http)
    det = Detector(s, db, feeds, notifier, http, http, LLMJudge(s, http))
    wg = WireGuardManager(s, db)
    app = create_app(Context(s, db, det, DeviceRegistry(db, s), wg, feeds, notifier))
    return TestClient(app), db


def login(c):
    assert c.post("/api/login", json={"password": "correct horse"}).status_code == 200


def test_requires_login(client):
    c, _ = client
    assert c.get("/api/overview").status_code == 401
    assert c.post("/api/login", json={"password": "nope"}).status_code == 401


def test_add_phone_returns_wireguard_config(client):
    c, db = client
    login(c)
    r = c.post("/api/devices/wireguard", json={"name": "Mom's iPhone", "tunnel": "lan"})
    assert r.status_code == 200
    body = r.json()
    assert "Endpoint = home.example.net:51820" in body["config"]
    assert "AllowedIPs = 10.8.0.1/32, 192.168.1.0/24" in body["config"]
    assert "DNS = 10.8.0.1" in body["config"]
    assert body["qr_svg"].startswith("<svg") or "<svg" in body["qr_svg"][:200]
    stored = db.get_device(body["device_id"])
    assert stored["ip"] == "10.8.0.2"
    assert "PrivateKey" not in str(stored)  # client private key is never kept server-side


def test_hold_approve_flow(client):
    c, db = client
    login(c)
    eid = db.add_event(3, "Mom's iPad", "secure-paypal-login.com", "secure-paypal-login.com",
                       "credential_harvest", 88, ["Fake sign-in"], "pending")
    ov = c.get("/api/overview").json()
    assert ov["pending"][0]["domain"] == "secure-paypal-login.com"
    assert c.post(f"/api/events/{eid}/approve", json={"duration": "day"}).status_code == 200
    assert db.override_for(["secure-paypal-login.com"], 3) == "allow"
    assert db.get_event(eid)["status"] == "approved"


def test_non_scam_blocks_hide_the_address(client):
    c, db = client
    login(c)
    db.add_event(3, "Laptop", "some-site.example", "some-site.example", "known_threat", 100, ["x"], "blocked")
    recent = c.get("/api/overview").json()["recent"]
    assert recent[0]["domain"] is None


def test_manual_block_list(client):
    c, db = client
    login(c)
    assert c.post("/api/overrides", json={"domain": "https://bad.example.com/path", "action": "block"}).status_code == 200
    assert db.override_for(["bad.example.com"], None) == "block"
