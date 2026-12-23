"""[TESTING-PHASE] allowances are off unless TESTING_PHASE=1, and the packaging check knows about them."""
import subprocess
import sys
from pathlib import Path

from guardian.config import load_settings
from guardian.dns_server import DNSHandler

ROOT = Path(__file__).resolve().parents[2]


def test_tailscale_clients_only_in_testing_phase(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path)); monkeypatch.setenv("ADMIN_PASSWORD", "x"); monkeypatch.setenv("SESSION_SECRET", "y")
    monkeypatch.delenv("TESTING_PHASE", raising=False); monkeypatch.delenv("ALLOWED_CLIENT_NETS", raising=False)
    s = load_settings()
    h = DNSHandler(s, None, None, None)
    assert h._client_allowed("192.168.1.40") and not h._client_allowed("100.100.233.56") and not s.testing_phase
    monkeypatch.setenv("TESTING_PHASE", "1")
    s = load_settings()
    assert DNSHandler(s, None, None, None)._client_allowed("100.100.233.56") and s.testing_phase


def test_http_peers_need_testing_phase(tmp_path):
    from tests.test_api import Settings, DB, FeedStore, Notifier, Detector, LLMJudge, WireGuardManager, DeviceRegistry, create_app, Context, login
    from fastapi.testclient import TestClient
    import httpx
    s = Settings(data_dir=tmp_path, offline=True, admin_password="correct horse", session_secret="x" * 64, wg_enabled=False)
    assert s.testing_phase is False
    db = DB(":memory:"); http = httpx.AsyncClient(); feeds = FeedStore(s); n = Notifier(s, http)
    det = Detector(s, db, feeds, n, http, http, LLMJudge(s, http))
    c = TestClient(create_app(Context(s, db, det, DeviceRegistry(db, s), WireGuardManager(s, db), feeds, n)))
    login(c)
    assert c.post("/api/admin/peers", json={"name": "p", "url": "http://deckhub:8081", "token": "gp_abcdefghij"}).status_code == 400
    assert c.post("/api/admin/peers", json={"name": "p", "url": "https://deckhub:8081", "token": "gp_abcdefghij"}).status_code == 200
    assert c.get("/api/admin/status").json()["testing_phase"] is False


def test_marker_tool_lists_and_checks():
    tool = ROOT / "tools" / "testing_phase.py"
    out = subprocess.run([sys.executable, str(tool)], capture_output=True, text=True, cwd=ROOT).stdout
    assert "config.py" in out and "options.js" in out and "testing_phase.dart" in out and "marker(s)" in out
    r = subprocess.run([sys.executable, str(tool), "--check"], capture_output=True, text=True, cwd=ROOT)
    # production: every shipped default (the extension's options.js included) is off, so the packaging check passes
    assert r.returncode == 0 and "0 shipped default(s) still on" in r.stdout
