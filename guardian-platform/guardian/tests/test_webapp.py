"""The web app at /app (iPhones): its files, and the API fields its page reads."""
import json
import re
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

STATIC = Path(__file__).resolve().parents[1] / "guardian" / "static"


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


def phone(c, name="Sarah"):
    assert c.post("/api/login", json={"password": "correct horse"}).status_code == 200
    tok = c.post("/api/devices/tokens", json={"name": name, "kind": "phone"}).json()["token"]
    return {"authorization": f"Bearer {tok}"}


def test_app_files(client):
    r = client.get("/app")
    assert r.status_code == 200 and 'rel="manifest"' in r.text and 'rel="apple-touch-icon"' in r.text
    m = client.get("/app/manifest.webmanifest")
    assert m.headers["content-type"].startswith("application/manifest+json")
    man = m.json()
    assert man["start_url"] == "/app" and man["display"] == "standalone"
    for icon in man["icons"]:
        i = client.get(icon["src"])
        assert i.status_code == 200 and i.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert client.get("/app/icon-99.png").status_code == 404
    sw = client.get("/app/sw.js")
    assert sw.status_code == 200 and "/api/" in sw.text            # API answers are never cached


def test_security_headers(client):
    h = client.get("/app").headers
    csp = h.get("content-security-policy", "")
    assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "connect-src 'self'" in csp
    assert h.get("x-content-type-options") == "nosniff" and h.get("x-frame-options") == "DENY"
    assert h.get("referrer-policy") == "no-referrer"


def test_node_failover_config(client):
    nj = client.get("/app/nodes.json").json()
    assert nj["nodes"] and nj["primary"] == nj["nodes"][0]           # primary (the PC) leads the list
    csp = client.get("/app").headers["content-security-policy"]
    for n in nj["nodes"]:
        assert n in csp                                             # the page may reach every node on failover
    origin = nj["nodes"][-1]                                        # a peer node's page calling this one
    r = client.options("/api/circle", headers={"origin": origin, "access-control-request-method": "GET",
                                               "access-control-request-headers": "authorization"})
    assert r.headers.get("access-control-allow-origin") == origin   # CORS lets the peer's page read the answer
    assert client.options("/api/circle", headers={"origin": "https://evil.example.com",
                                                   "access-control-request-method": "GET"}).headers.get("access-control-allow-origin") is None


CALLS = {   # every API path in app.html -> a concrete request to it
    "/api/calls/lookup": ("GET", "/api/calls/lookup?number=2565550100"),
    "/api/circle": ("GET", "/api/circle"),
    "/api/circle/ask": ("POST", "/api/circle/ask"),
    "/api/circle/dashboard": ("GET", "/api/circle/dashboard"),
    "/api/circle/holds/": ("POST", "/api/circle/holds/1"),
    "/api/circle/invite": ("POST", "/api/circle/invite"),
    "/api/circle/join": ("POST", "/api/circle/join"),
    "/api/circle/members/": ("DELETE", "/api/circle/members/999"),
    "/api/circle/requests/": ("POST", "/api/circle/requests/x/answer"),
    "/api/corrections": ("POST", "/api/corrections"),
    "/api/corrections/mine": ("GET", "/api/corrections/mine"),
    "/api/ext/check": ("POST", "/api/ext/check"),
    "/api/ext/policy": ("GET", "/api/ext/policy"),
    # Protect tab + breach watch (guardian_features)
    "/api/f/pay/questions": ("GET", "/api/f/pay/questions"),
    "/api/f/pay/assess": ("POST", "/api/f/pay/assess"),
    "/api/f/safeword": ("GET", "/api/f/safeword"),
    "/api/f/safeword/verify": ("POST", "/api/f/safeword/verify"),
    "/api/f/recovery/options": ("GET", "/api/f/recovery/options"),
    "/api/f/recovery": ("POST", "/api/f/recovery"),
    "/api/f/recovery/step": ("POST", "/api/f/recovery/step"),
    "/api/f/breach/watch": ("POST", "/api/f/breach/watch"),
}


def test_page_only_calls_existing_routes(client):
    """Every API path the page uses must answer from a real route (a renamed route would break the iPhone app)."""
    html = (STATIC / "app.html").read_text(encoding="utf-8")
    used = set(re.findall(r'"(/api/[a-z/]+)', html))
    assert used and used <= CALLS.keys(), used - CALLS.keys()
    h = phone(client)
    for u in used:
        method, path = CALLS[u]
        r = client.request(method, path, headers=h, json={})
        assert not (r.status_code == 404 and r.json().get("detail") == "Not Found"), u    # FastAPI's "no such route"


def test_fields_the_page_reads(client):
    h = phone(client)
    d = client.get("/api/circle/dashboard", headers=h).json()
    assert {"totals", "pending_holds", "recent", "circle"} <= d.keys() and "open_requests" in d["circle"]
    assert {"checked", "stopped", "scam_calls"} <= d["totals"].keys()
    v = client.get("/api/circle", headers=h).json()
    assert {"me", "members", "requests", "holds", "holds_waiting"} <= v.keys() and v["me"]["role"] in ("owner", "verifier")
    assert client.post("/api/circle/ask", headers=h, json={"kind": "message", "summary": "Is this safe? call 256-555-0100", "score": 0}).status_code == 200
    req = client.get("/api/circle", headers=h).json()["requests"][0]
    assert req["from_you"] and req["status"] == "open" and "256-555-0100" not in req["summary"]    # redacted
    n = client.get("/api/calls/lookup", params={"number": "+1 256 555 0100"}, headers=h).json()
    assert {"category", "reports"} <= n.keys()
    assert client.post("/api/corrections", headers=h, json={"kind": "site", "verdict": "missed", "note": "test", "build": "web"}).status_code == 200
    assert client.get("/api/corrections/mine", headers=h).json()["items"][0]["verdict"] == "missed"


def test_invite_join_flow(client):
    h = phone(client)
    code = client.post("/api/circle/invite", headers=h, json={"name": "Mom"}).json()["code"]
    j = client.post("/api/circle/join", json={"code": code, "name": "Mom"})
    assert j.status_code == 200 and j.json()["role"] == "verifier"
    mom = {"authorization": f"Bearer {j.json()['token']}"}
    assert client.get("/api/circle", headers=mom).json()["me"]["role"] == "verifier"
