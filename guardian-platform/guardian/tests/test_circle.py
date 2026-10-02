"""Trusted circle: invites, roles, verification requests, hold decisions, dashboard, replication."""
import os

import pytest

from guardian.guardian_addons.circle import CircleStore


@pytest.fixture
def app(tmp_path):
    os.environ["GUARDIAN_NODE_NAME"] = f"node-{tmp_path.name}"
    from tests.test_api import client as _c, login
    c, db = _c.__wrapped__(tmp_path)
    login(c)
    owner = c.post("/api/devices/tokens", json={"name": "Mom's phone", "kind": "phone"}).json()
    return c, db, {"Authorization": f"Bearer {owner['token']}"}, owner["device_id"]


def _join(c, owner_h, name="Ben"):
    code = c.post("/api/circle/invite", json={"name": name}, headers=owner_h).json()["code"]
    j = c.post("/api/circle/join", json={"code": code, "name": name})
    assert j.status_code == 200, j.text
    return {"Authorization": f"Bearer {j.json()['token']}"}, j.json()["device_id"], code


def test_invite_join_roles_and_removal(app):
    c, db, owner, owner_id = app
    assert c.get("/api/circle").status_code == 401
    v = c.get("/api/circle", headers=owner).json()
    assert v["me"]["role"] == "owner" and [m["you"] for m in v["members"]] == [True]
    ver, ver_id, code = _join(c, owner)
    assert len(code) == 11 and "-" in code
    assert code not in "\n".join(db.conn.iterdump())                                 # only the hash is kept
    assert c.post("/api/circle/join", json={"code": code, "name": "Again"}).status_code == 403      # single use
    assert c.post("/api/circle/join", json={"code": "AAAAA-BBBBB", "name": "Nope"}).status_code == 403
    v = c.get("/api/circle", headers=ver).json()
    assert v["me"]["role"] == "verifier" and {m["role"] for m in v["members"]} == {"owner", "verifier"}
    assert c.post("/api/circle/invite", json={"name": "x"}, headers=ver).status_code == 403       # verifiers cannot invite
    assert c.delete(f"/api/circle/members/{owner_id}", headers=ver).status_code == 403
    assert c.delete(f"/api/circle/members/{owner_id}", headers=owner).status_code == 400          # not yourself
    assert c.delete(f"/api/circle/members/{ver_id}", headers=owner).status_code == 200
    assert c.get("/api/circle", headers=ver).status_code == 401                                   # the token is revoked


def test_join_is_throttled(app):
    c, db, owner, _ = app
    codes = [c.post("/api/circle/join", json={"code": f"WRONG-{i:05d}", "name": "x"}).status_code for i in range(10)]
    assert codes[:8] == [403] * 8 and codes[8:] == [429, 429]


def test_ask_and_answer(app):
    c, db, owner, _ = app
    ver, _, _ = _join(c, owner)
    r = c.post("/api/circle/ask", json={"kind": "call", "summary": "Man from the bank said call 334-555-0142 about my account", "score": 60},
               headers=owner).json()
    assert "334-555-0142" not in "\n".join(db.conn.iterdump()) and "[PHONE]" in r["summary"]
    rid = r["id"]
    assert c.post(f"/api/circle/requests/{rid}/answer", json={"verdict": "scam"}, headers=owner).status_code == 403    # not your own
    assert c.post(f"/api/circle/requests/{rid}/answer", json={"verdict": "maybe"}, headers=ver).status_code == 400
    seen = c.get("/api/circle", headers=ver).json()["requests"][0]
    assert seen["status"] == "open" and seen["from"] == "Mom's phone" and seen["from_you"] is False
    assert c.post(f"/api/circle/requests/{rid}/answer", json={"verdict": "scam", "note": "Hang up, I'll call the bank"}, headers=ver).status_code == 200
    assert c.post(f"/api/circle/requests/{rid}/answer", json={"verdict": "safe"}, headers=ver).status_code == 409
    mine = c.get("/api/circle", headers=owner).json()["requests"][0]
    assert mine["status"] == "scam" and mine["answered_by"] == "Ben" and mine["from_you"] is True and "Hang up" in mine["note"]
    assert c.post("/api/circle/requests/nope/answer", json={"verdict": "safe"}, headers=ver).status_code == 404


def test_scam_call_alert_reaches_the_circle(app):
    c, db, owner, _ = app
    ver, _, _ = _join(c, owner)
    assert c.post("/api/calls/escalate", json={"call_id": "call-1", "score": 90, "summary": "Asking for gift cards"}, headers=owner).status_code == 200
    r = c.get("/api/circle", headers=ver).json()["requests"][0]
    assert r["alert"] is True and r["kind"] == "call" and r["score"] == 90 and r["status"] == "open"


def test_only_a_verifier_decides_holds(app):
    c, db, owner, _ = app
    ver, _, _ = _join(c, owner)
    eid = db.add_event(3, "Mom's iPad", "secure-paypal-login.com", "secure-paypal-login.com", "credential_harvest", 88, ["Fake sign-in"], "pending")
    o = c.get("/api/circle", headers=owner).json()
    assert o["holds"] == [] and o["holds_waiting"] == 1
    h = c.get("/api/circle", headers=ver).json()["holds"]
    assert h[0]["id"] == eid and h[0]["label"] == "Fake sign-in or payment page"
    assert c.post(f"/api/circle/holds/{eid}", json={"decision": "approve"}, headers=owner).status_code == 403
    assert c.post(f"/api/circle/holds/{eid}", json={"decision": "deny"}, headers=ver).status_code == 200
    assert db.get_event(eid)["status"] == "denied"
    assert c.post(f"/api/circle/holds/{eid}", json={"decision": "approve"}, headers=ver).status_code == 409
    assert db.override_for(["secure-paypal-login.com"], 3) == "block"


def test_dashboard_counts_without_addresses(app):
    c, db, owner, _ = app
    db.add_stats(120, 7)
    db.add_event(3, "Mom's iPad", "bad.example", "bad.example", "known_threat", 95, ["listed"], "blocked")
    c.post("/api/calls/escalate", json={"call_id": "call-2", "score": 80, "summary": "Threats"}, headers=owner)
    d = c.get("/api/circle/dashboard", headers=owner).json()
    assert len(d["week"]) == 7 and d["week"][-1]["checked"] == 120 and d["week"][-1]["stopped"] == 7 and d["week"][-1]["calls"] == 1
    assert d["totals"]["scam_calls"] == 1 and d["circle"] == {"verifiers": 0, "members": 1, "open_requests": 1}
    assert d["me"]["role"] == "owner" and {r["label"] for r in d["recent"]} == {"Scam call", "Known scam or malware site"}
    assert "bad.example" not in str(d)
    assert c.get("/api/circle/dashboard").status_code == 401


def test_admin_panel_manages_the_circle(app):
    c, db, owner, owner_id = app
    code = c.post("/api/admin/circle/invite", json={"name": "Neighbour"}).json()["code"]
    assert c.post("/api/circle/join", json={"code": code, "name": "Neighbour"}).status_code == 200
    v = c.get("/api/admin/circle").json()
    assert [m["role"] for m in v["members"]] == ["owner", "verifier"] and "dashboard" in v
    assert c.post(f"/api/admin/circle/members/{owner_id}/role", json={"role": "verifier"}).status_code == 200
    assert c.get("/api/circle", headers=owner).json()["me"]["role"] == "verifier"
    assert c.post(f"/api/admin/circle/members/{owner_id}/role", json={"role": "boss"}).status_code == 400
    assert c.delete(f"/api/admin/circle/members/{v['members'][1]['id']}").status_code == 200
    c.post("/api/logout")
    assert c.get("/api/admin/circle").status_code == 401


def test_roles_and_requests_replicate(app, tmp_path):
    c, db, owner, _ = app
    ver, _, _ = _join(c, owner)
    rid = c.post("/api/circle/ask", json={"kind": "site", "summary": "Is this shop real", "score": 30}, headers=owner).json()["id"]
    exp = c.app.state.admin["export"]()
    assert {m["role"] for m in exp["circle"]["members"]} == {"verifier"} and exp["circle"]["requests"][0]["id"] == rid

    os.environ["GUARDIAN_NODE_NAME"] = "other-node"
    from tests.test_api import client as _c
    other = tmp_path / "other"
    other.mkdir()
    c2, db2 = _c.__wrapped__(other)
    res = c2.app.state.admin["import"](exp, "peer:test")
    assert res["replicated"]["circle"] == {"members": 1, "requests": 1}
    assert c2.get("/api/circle", headers=ver).json()["me"]["role"] == "verifier"          # the same phone, the other node
    assert c2.post(f"/api/circle/requests/{rid}/answer", json={"verdict": "safe"}, headers=ver).status_code == 200
    back = c.app.state.admin["import"](c2.app.state.admin["export"](), "peer:test")       # the answer travels home
    assert back["replicated"]["circle"]["requests"] == 1
    assert c.get("/api/circle", headers=owner).json()["requests"][0]["status"] == "safe"
    assert c.app.state.admin["import"](c2.app.state.admin["export"](), "peer:test")["replicated"]["circle"] == {"members": 0, "requests": 0}
    # junk from a peer is ignored
    s: CircleStore = c.app.state.circle
    assert s.import_({"members": [{"token_hash": "x", "role": "owner", "ts": 1}], "requests": [{"id": "zz"}, "nope"]}) == {"members": 0, "requests": 0}
    assert s.import_("nope") == {"members": 0, "requests": 0}
