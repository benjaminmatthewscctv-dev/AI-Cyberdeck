"""Admin panel: lists, verdict labels, jobs, AI nodes, peers and knowledge exchange."""
import json
import time

import pytest

from guardian.guardian_addons import admin as admin_mod


def _app(tmp_path):
    import os
    os.environ["GUARDIAN_NODE_NAME"] = f"node-{tmp_path.name}"     # every node in a test needs its own name
    from tests.test_api import client as _c, login
    c, db = _c.__wrapped__(tmp_path)
    return c, db, login


def test_admin_routes_need_a_session(tmp_path):
    c, db, login = _app(tmp_path)
    assert c.get("/api/admin/status").status_code == 401
    assert c.get("/api/admin/export").status_code == 401
    assert c.get("/admin").status_code == 200                   # the page itself signs you in
    login(c)
    st = c.get("/api/admin/status").json()
    assert st["feeds"]["known_bad"] >= 0 and "sentinel" in st and st["ai"]["enabled"] is False


def test_lists_roundtrip_and_feed_reload(tmp_path):
    c, db, login = _app(tmp_path)
    login(c)
    r = c.post("/api/admin/lists/block", json={"add": ["https://Evil-Site.example/login", "not a domain", "203.0.113.1"]}).json()
    assert r["added"] == ["evil-site.example"] and len(r["rejected"]) == 2
    assert "evil-site.example" in c.get("/api/admin/lists/block").json()["entries"]
    # the resolver sees it immediately, without a restart
    v = c.post("/api/check", json={"domain": "evil-site.example"}).json()
    assert v["verdict"] == "blocked" and v["category"] == "known_threat"
    r = c.post("/api/admin/lists/block", json={"remove": ["evil-site.example"]}).json()
    assert r["removed"] == ["evil-site.example"] and r["entries"] == []
    assert c.get("/api/admin/lists/nope").status_code == 404
    r = c.post("/api/admin/lists/legit_extra", json={"add": ["www.redstonefcu.org", "bad url with spaces"]}).json()
    assert "https://www.redstonefcu.org" in r["added"][0] and r["rejected"] == ["bad url with spaces"]
    c.post("/api/admin/lists/legit_extra", json={"remove": r["added"]})


def test_label_is_override_list_entry_and_verdict(tmp_path):
    c, db, login = _app(tmp_path)
    login(c)
    r = c.post("/api/admin/verdicts/label", json={"host": "login.scam-site.example", "label": "bad"}).json()
    assert r["registered"] == "scam-site.example" and r["list"] == "block"
    assert db.override_for(["scam-site.example"], None) == "block"
    assert db.verdict_get("login.scam-site.example")["score"] == 100
    assert "scam-site.example" in c.get("/api/admin/lists/block").json()["entries"]
    # flipping the label moves it between the lists
    r = c.post("/api/admin/verdicts/label", json={"host": "login.scam-site.example", "label": "good"}).json()
    assert "scam-site.example" not in c.get("/api/admin/lists/block").json()["entries"]
    assert "scam-site.example" in c.get("/api/admin/lists/allow").json()["entries"]
    assert db.verdict_get("login.scam-site.example")["score"] == 0
    rows = c.get("/api/admin/verdicts?q=scam-site").json()["verdicts"]
    assert rows and rows[0]["host"] == "login.scam-site.example"
    assert c.delete("/api/admin/verdicts/login.scam-site.example").status_code == 200
    assert db.verdict_get("login.scam-site.example") is None
    for name in ("legit_extra", "phish_extra"):
        c.post(f"/api/admin/lists/{name}", json={"remove": ["https://login.scam-site.example/"]})


def test_recheck_runs_the_pipeline(tmp_path):
    c, db, login = _app(tmp_path)
    login(c)
    a = c.post("/api/admin/verdicts/recheck", json={"host": "secure-paypal-login-verify.com"}).json()
    assert a["score"] >= 50 and a["host"] == "secure-paypal-login-verify.com"
    assert c.post("/api/admin/verdicts/recheck", json={"host": "no dots"}).status_code == 400


def test_caller_overrides(tmp_path):
    c, db, login = _app(tmp_path)
    login(c)
    assert c.post("/api/admin/callers/override", json={"number": "(256) 555-0100", "category": "scam", "note": "gift card caller"}).status_code == 200
    assert c.post("/api/admin/callers/override", json={"number": "2565550100", "category": "bogus"}).status_code == 400
    d = c.get("/api/admin/callers").json()
    assert d["overrides"][0]["category"] == "scam" and len(d["overrides"][0]["nhash"]) == 64
    # a phone asking about that number gets the administrator's word
    tok = c.post("/api/devices/tokens", json={"name": "phone", "kind": "phone"}).json()["token"]
    v = c.get("/api/calls/lookup?number=2565550100", headers={"Authorization": f"Bearer {tok}"}).json()
    assert v["category"] == "scam" and v["confidence"] == 100
    assert c.delete(f"/api/admin/callers/override/{d['overrides'][0]['nhash']}").status_code == 200
    assert c.get("/api/admin/callers").json()["overrides"] == []


def test_jobs_validate_and_run(tmp_path, monkeypatch):
    c, db, login = _app(tmp_path)
    login(c)
    assert c.post("/api/admin/jobs", json={"kind": "score", "run": "../etc"}).status_code == 400
    assert c.post("/api/admin/jobs", json={"kind": "pull", "feeds": ["evil"]}).status_code == 400
    assert c.post("/api/admin/jobs", json={"kind": "diff", "run": "r2"}).status_code == 400
    assert admin_mod.JobRunner.build_args(admin_mod.JobBody(kind="score", run="r1", mode="enriched", pos=5, neg=50, threshold=60)) == \
        ["score", "--mode", "enriched", "--run", "r1", "--threshold", "60", "--pos", "5", "--neg", "50"]
    # a real subprocess: `corpus --help` is not allowed, so run a score with only the extra files (no feeds cached)
    runner = c.app.state.admin["runner"]
    runner.root = tmp_path
    (tmp_path / "corpus").mkdir()
    (tmp_path / "corpus" / "__main__.py").write_text("import sys; print('hello from job'); print('args', sys.argv[1:])")
    j = c.post("/api/admin/jobs", json={"kind": "report", "run": "r1"}).json()
    for _ in range(50):
        d = c.get(f"/api/admin/jobs/{j['id']}").json()
        if not d["running"]:
            break
        time.sleep(0.1)
    assert d["code"] == 0 and any("hello from job" in l for l in d["log"])
    assert c.get("/api/admin/jobs").json()["jobs"][0]["id"] == j["id"]
    assert c.get("/api/admin/jobs/999").status_code == 404
    assert c.get("/api/admin/runs/bad id").status_code == 400
    assert c.get("/api/admin/runs/never").status_code == 404


def test_ai_nodes_switch_the_judge(tmp_path):
    c, db, login = _app(tmp_path)
    login(c)
    d = c.get("/api/admin/ai").json()
    assert set(d["nodes"]) >= {"this-pc", "pi5"} and d["active"]["enabled"] is False
    r = c.post("/api/admin/ai", json={"node": "pi5", "base_url": "http://deckhub:8100/v1", "model": "local"}).json()
    assert r["active"]["enabled"] is True and r["active"]["model"] == "local" and r["active"]["node"] == "pi5"
    assert json.loads(db.kv_get("admin:ai"))["provider"] == "openai"
    assert c.post("/api/admin/ai", json={"node": "nope"}).status_code == 404
    r = c.post("/api/admin/ai", json={"node": "off"}).json()
    assert r["active"]["enabled"] is False
    assert c.post("/api/admin/ai/test", json={"url": "example.com"}).status_code == 400
    r = c.post("/api/admin/ai", json={"provider": "anthropic", "model": "claude-haiku-4-5-20251001", "api_key": "sk-test"}).json()
    assert r["active"]["provider"] == "anthropic" and "sk-test" not in json.dumps(c.get("/api/admin/status").json())


def test_knowledge_export_import_and_peer_tokens(tmp_path):
    c, db, login = _app(tmp_path)
    login(c)
    c.post("/api/admin/lists/block", json={"add": ["shared-bad.example"]})
    db.verdict_put("ai-judged.example", 85, "fake_support", ["AI review: fake support"], "deep", 3600)
    db.verdict_put("quick.example", 30, None, [], "quick", 3600)        # not shared: not deep, not labelled
    c.post("/api/admin/callers/override", json={"number": "2565550100", "category": "scam"})
    exp = c.get("/api/admin/export").json()
    assert exp["v"] == 1 and "shared-bad.example" in exp["block"]
    assert {v["host"] for v in exp["verdicts"]} == {"ai-judged.example"}
    assert exp["caller_overrides"][0]["category"] == "scam"

    # a peer token lets another node pull without a dashboard session; the pull is audited
    tok = c.post("/api/admin/peers/tokens", json={"name": "pi5"}).json()
    c2 = type(c)(c.app)
    assert c2.get("/api/admin/export").status_code == 401
    assert c2.get("/api/admin/export", headers={"Authorization": "Bearer gp_wrong"}).status_code == 401
    assert c2.get("/api/admin/export", headers={"Authorization": f"Bearer {tok['token']}"}).json()["v"] == 1
    assert any(a["action"] == "export_knowledge" and a["actor"] == "peer:pi5" for a in c.get("/api/audit").json()["audit"])
    assert c.delete(f"/api/admin/peers/tokens/{tok['id']}").status_code == 200
    assert c2.get("/api/admin/export", headers={"Authorization": f"Bearer {tok['token']}"}).status_code == 401

    # importing into a fresh node: lists, verdicts and caller overrides (same salt) land; junk is ignored
    c3, db3, login3 = _app(tmp_path / "node2")
    login3(c3)
    exp["verdicts"].append({"host": "expired.example", "score": 90, "expires_at": time.time() - 5})
    exp["verdicts"].append({"host": "junk", "score": "x"})
    exp["indicators"] = [{"kind": "domain", "value": "op-site.example", "sources": ["a1"], "last_seen": time.time()},
                         {"kind": "crypto", "value": "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq", "sources": ["a1"], "last_seen": time.time()}]
    r = c3.post("/api/admin/import", json={"export": exp, "source": "peer:test"}).json()["result"]
    assert r["block"] == 1 and r["verdicts"] == 1 and r["caller_overrides"] == 1 and r["indicators"] == 2
    assert db3.verdict_get("ai-judged.example")["source"] == "peer"
    assert "Shared by peer:test" in db3.verdict_get("ai-judged.example")["reasons"]
    assert db3.verdict_get("expired.example") is None
    assert "shared-bad.example" in c3.get("/api/admin/lists/block").json()["entries"]
    assert c3.post("/api/check", json={"domain": "shared-bad.example"}).json()["verdict"] == "blocked"
    assert c3.post("/api/admin/import", json={"export": {"v": 2}}).status_code == 400
    # a local override is never overwritten by a peer's opinion
    db3.verdict_put("mine.example", 0, None, ["Labelled by the administrator"], "override", 3600)
    exp["verdicts"] = [{"host": "mine.example", "score": 99, "expires_at": time.time() + 9999, "source": "deep"}]
    c3.post("/api/admin/import", json={"export": exp})
    assert db3.verdict_get("mine.example")["score"] == 0


def test_peer_sync_against_a_live_peer(tmp_path):
    """Two apps in one process: node B pulls from node A through the real HTTP export."""
    import asyncio
    import httpx
    ca, dba, login = _app(tmp_path / "a")
    login(ca)
    ca.post("/api/admin/lists/block", json={"add": ["from-node-a.example"]})
    tok = ca.post("/api/admin/peers/tokens", json={"name": "node-b"}).json()["token"]

    cb, dbb, loginb = _app(tmp_path / "b")
    loginb(cb)
    # point node B's outbound client at node A's ASGI app
    from tests.test_security_fixes import _detector_of
    det_b = _detector_of(cb)
    det_b.api_client = httpx.AsyncClient(transport=httpx.ASGITransport(app=ca.app), base_url="http://node-a")
    pid = cb.post("/api/admin/peers", json={"name": "node-a", "url": "http://node-a", "token": tok}).json()["id"]
    assert cb.post("/api/admin/peers", json={"name": "x", "url": "ftp://nope", "token": "gp_abcdefgh"}).status_code == 400
    r = cb.post(f"/api/admin/peers/{pid}/sync").json()
    assert r["ok"] and r["result"]["block"] == 1
    assert "from-node-a.example" in cb.get("/api/admin/lists/block").json()["entries"]
    p = cb.get("/api/admin/peers").json()["peers"][0]
    assert p["last_sync"] and json.loads(p["last_result"])["block"] == 1
    # revoked on A -> B's next sync fails loudly and records it
    ca.delete("/api/admin/peers/tokens/1")
    assert cb.post(f"/api/admin/peers/{pid}/sync").status_code == 502
    assert cb.get("/api/admin/peers").json()["peers"][0]["last_result"].startswith("failed")
    assert cb.delete(f"/api/admin/peers/{pid}").status_code == 200
    asyncio.run(det_b.api_client.aclose())


def test_sentinel_status_reads_the_agent_dir(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".guardian-agent").mkdir(parents=True)
    (home / ".guardian-agent" / "config.json").write_text(json.dumps({"server": "https://box", "token": "gd_x", "mode": "shadow", "listen_port": 8377}))
    (home / ".guardian-agent" / "sessions.log").write_text(json.dumps({"ts": time.time(), "score": 80, "sequence": "S>D>R", "tags": ["a"], "mode": "shadow"}) + "\n")
    monkeypatch.setattr(admin_mod.Path, "home", staticmethod(lambda: home))
    c, db, login = _app(tmp_path)
    login(c)
    s = c.get("/api/admin/sentinel").json()
    assert s["installed"] and s["linked"] and s["mode"] == "shadow" and s["sessions"][0]["score"] == 80
    assert "gd_x" not in json.dumps(s)
