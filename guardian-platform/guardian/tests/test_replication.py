"""Redundant nodes: two apps sync both ways and end up showing the same information."""
import asyncio

import httpx
import pytest


def _node(tmp_path, monkeypatch, name):
    monkeypatch.setenv("GUARDIAN_NODE_NAME", name)
    from tests.test_api import client as _c, login
    c, db = _c.__wrapped__(tmp_path / name)
    login(c)
    return c, db


@pytest.fixture
def pair(tmp_path, monkeypatch):
    a, dba = _node(tmp_path, monkeypatch, "homepc")
    b, dbb = _node(tmp_path, monkeypatch, "deckhub")
    from tests.test_security_fixes import _detector_of
    # each node's outbound client talks to the other node's ASGI app
    _detector_of(a).api_client = httpx.AsyncClient(transport=httpx.ASGITransport(app=b.app), base_url="http://deckhub")
    _detector_of(b).api_client = httpx.AsyncClient(transport=httpx.ASGITransport(app=a.app), base_url="http://homepc")
    ta = a.post("/api/admin/peers/tokens", json={"name": "deckhub"}).json()["token"]
    tb = b.post("/api/admin/peers/tokens", json={"name": "homepc"}).json()["token"]
    pa = a.post("/api/admin/peers", json={"name": "deckhub", "url": "http://deckhub", "token": tb}).json()["id"]
    pb = b.post("/api/admin/peers", json={"name": "homepc", "url": "http://homepc", "token": ta}).json()["id"]

    def sync():
        ra = a.post(f"/api/admin/peers/{pa}/sync").json()
        rb = b.post(f"/api/admin/peers/{pb}/sync").json()
        return ra["result"], rb["result"]

    yield a, dba, b, dbb, sync
    for c in (a, b):
        asyncio.run(_detector_of(c).api_client.aclose())


def test_phone_token_works_on_both_and_revocation_spreads(pair):
    a, dba, b, dbb, sync = pair
    phone = a.post("/api/devices/tokens", json={"name": "Z Fold7", "kind": "phone"}).json()
    h = {"Authorization": f"Bearer {phone['token']}"}
    assert b.get("/api/ext/policy", headers=h).status_code == 401          # not replicated yet
    sync()
    assert b.get("/api/ext/policy", headers=h).status_code == 200          # same link code, other node
    assert any(d["name"] == "Z Fold7" for d in b.get("/api/devices/tokens").json())
    rid = next(d["id"] for d in b.get("/api/devices/tokens").json() if d["name"] == "Z Fold7")
    assert b.delete(f"/api/devices/tokens/{rid}").status_code == 200       # revoked on the deck hub...
    sync()
    assert a.get("/api/ext/policy", headers=h).status_code == 401          # ...is revoked on the home PC too
    sync()
    assert b.get("/api/ext/policy", headers=h).status_code == 401          # and never comes back


def test_lists_and_overrides_last_change_wins(pair):
    a, dba, b, dbb, sync = pair
    a.post("/api/admin/lists/block", json={"add": ["scam-one.example", "scam-two.example"]})
    a.post("/api/overrides", json={"domain": "my-bank.example", "action": "allow"})
    sync()
    assert set(b.get("/api/admin/lists/block").json()["entries"]) == {"scam-one.example", "scam-two.example"}
    assert b.post("/api/check", json={"domain": "scam-one.example"}).json()["verdict"] == "blocked"
    assert dbb.override_for(["my-bank.example"], None) == "allow"
    # a removal on the other node travels back, and a later re-add on the first node wins again
    b.post("/api/admin/lists/block", json={"remove": ["scam-two.example"]})
    oid = next(o["id"] for o in b.get("/api/overrides").json() if o["domain"] == "my-bank.example")
    b.delete(f"/api/overrides/{oid}")
    sync(); sync()
    assert a.get("/api/admin/lists/block").json()["entries"] == ["scam-one.example"]
    assert dba.override_for(["my-bank.example"], None) is None
    import time; time.sleep(0.01)
    a.post("/api/admin/lists/block", json={"add": ["scam-two.example"]})
    sync(); sync()
    assert "scam-two.example" in b.get("/api/admin/lists/block").json()["entries"]
    assert "scam-two.example" in a.get("/api/admin/lists/block").json()["entries"]


def test_caller_reports_and_sessions_replicate_without_duplicates(pair):
    a, dba, b, dbb, sync = pair
    tok = a.post("/api/devices/tokens", json={"name": "Z Fold7", "kind": "phone"}).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}
    sync()
    # the phone fails over to the deck hub and reports there; the home PC learns it
    for _ in range(3):
        assert b.post("/api/calls/report", json={"number": "2565550100", "category": "scam", "score": 90}, headers=h).status_code == 200
    a.post("/api/calls/report", json={"number": "2565550100", "category": "scam", "score": 80}, headers=h)
    assert b.post("/api/ingest/session", json={"household": "house-abc123", "kind": "call", "tags": [], "score": 40}, headers=h).status_code == 200
    for _ in range(3):
        sync()
    for c in (a, b):
        v = c.get("/api/calls/lookup?number=2565550100", headers=h).json()
        assert v["category"] == "scam" and v["reports"] == 2, v            # one per node per day, both visible, no echo
        assert c.get("/api/center/overview").json()["sessions"] == 1
    # envelopes never travel: the replicated session row has none
    assert dba.conn.execute("SELECT COUNT(*) FROM sessions WHERE envelope IS NOT NULL").fetchone()[0] == 0


def test_same_node_name_is_refused(tmp_path, monkeypatch):
    a, dba = _node(tmp_path, monkeypatch, "same")
    exp = a.get("/api/admin/export").json()
    r = a.post("/api/admin/import", json={"export": exp}).json()["result"]
    assert any("GUARDIAN_NODE_NAME" in s for s in r["skipped"])
