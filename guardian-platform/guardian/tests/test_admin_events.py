"""GET /api/admin/events: the full, filterable detection log used by the phone app's Admin tab."""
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
    return TestClient(app), db


def test_requires_admin_session(client):
    c, _ = client
    assert c.get("/api/admin/events").status_code == 401


def test_full_log_with_filters(client):
    c, db = client
    db.add_event(None, "Mom's phone", "fake-bank.top", "fake-bank.top", "credential_harvest", 92, ["Login form on a look-alike site"], "pending")
    db.add_event(None, "Dad's tablet", "ads.example.net", "example.net", "known_threat", 100, ["Listed as dangerous"], "blocked")
    for i in range(60):
        db.add_event(None, "Kitchen PC", f"bad{i}.example.org", "example.org", "known_threat", 100, [], "blocked")
    assert c.post("/api/login", json={"password": "correct horse"}).status_code == 200
    all_ = c.get("/api/admin/events").json()
    assert all_["total"] == 62 and all_["events"][0]["device"] == "Kitchen PC"         # newest first, beyond /overview's 40
    assert all_["events"][0]["domain"] is None            # a non-scam block keeps its address private (dashboard rule)
    pending = c.get("/api/admin/events", params={"status": "pending"}).json()["events"]
    assert len(pending) == 1 and pending[0]["device"] == "Mom's phone" and pending[0]["reasons"]
    hit = c.get("/api/admin/events", params={"q": "dad"}).json()["events"]
    assert len(hit) == 1 and hit[0]["device"] == "Dad's tablet"
    assert c.get("/api/admin/events", params={"limit": 5}).json()["total"] == 5
    assert c.get("/api/admin/events", params={"status": "bogus"}).status_code == 400
