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
    assert d["totals"]["scam_calls"] == 1 and d["circle"] == {"verifiers": 0, "members": 1, "caregivers": 0, "open_requests": 1}
    assert d["me"]["role"] == "owner" and {r["label"] for r in d["recent"]} == {"Scam call", "Known scam or malware site"}
    assert "bad.example" not in str(d)
    assert c.get("/api/circle/dashboard").status_code == 401


def test_caregiver_role_reads_but_never_decides_and_is_logged(app):
    c, db, owner, owner_id = app
    # an invite carries the role; a bad role is refused; the old invite shape is still a verifier invite
    assert c.post("/api/circle/invite", json={"name": "Aunt May", "role": "boss"}, headers=owner).status_code == 400
    inv = c.post("/api/circle/invite", json={"name": "Aunt May", "role": "caregiver"}, headers=owner).json()
    assert inv["role"] == "caregiver"
    j = c.post("/api/circle/join", json={"code": inv["code"], "name": "Aunt May"})
    assert j.status_code == 200 and j.json()["role"] == "caregiver"
    care = {"Authorization": f"Bearer {j.json()['token']}"}
    ver, _, _ = _join(c, owner)                                                                  # the default role is still verifier
    eid = db.add_event(3, "Mom's iPad", "secure-paypal-login.com", "secure-paypal-login.com", "credential_harvest", 88, ["Fake sign-in"], "pending")
    v = c.get("/api/circle", headers=care).json()
    assert v["me"]["role"] == "caregiver" and v["me"]["can_decide"] is False and "decide_hold" in v["me"]["barred"]
    assert v["holds"][0]["id"] == eid                                                            # may read what is held
    assert {m["role"] for m in v["members"]} == {"owner", "verifier", "caregiver"}
    assert c.get("/api/circle/dashboard", headers=care).json()["circle"]["caregivers"] == 1
    # may NOT decide the hold, invite or remove anyone
    r = c.post(f"/api/circle/holds/{eid}", json={"decision": "approve"}, headers=care)
    assert r.status_code == 403 and "caregiver" in r.json()["detail"].lower() and db.get_event(eid)["status"] == "pending"
    assert c.post("/api/circle/invite", json={"name": "x"}, headers=care).status_code == 403
    assert c.delete(f"/api/circle/members/{owner_id}", headers=care).status_code == 403
    assert c.post(f"/api/circle/holds/{eid}", json={"decision": "deny"}, headers=ver).status_code == 200    # a verifier still decides
    # may ask and answer, and it all lands on the caregiver log that verifiers and the owner see
    rid = c.post("/api/circle/ask", json={"kind": "message", "summary": "Mom got a text from 256-555-0101 about a parcel", "score": 40}, headers=care).json()["id"]
    assert c.post(f"/api/circle/requests/{rid}/answer", json={"verdict": "scam"}, headers=ver).status_code == 200
    assert c.get("/api/circle/caregiver_log", headers=care).status_code == 403
    log = c.get("/api/circle/caregiver_log", headers=ver).json()
    actions = [e["action"] for e in log["entries"]]
    assert actions[0] == "ask" and "decide_hold (refused)" in actions and "read_circle" in actions and "read_dashboard" in actions
    refused = next(e for e in log["entries"] if e["refused"])
    assert refused["who"] == "Aunt May" and "approve" in refused["target"]
    assert log["caregivers"][0]["name"] == "Aunt May" and "add_payee" in log["barred"]
    assert c.get("/api/circle/caregiver_log", headers=owner).status_code == 200
    assert "256-555-0101" not in "\n".join(db.conn.iterdump())                                   # the log is redacted like everything else
    admin_log = c.get("/api/admin/circle/caregiver_log").json()
    assert admin_log["entries"] and admin_log["barred"]
    # the feature layer's view of the same facts: role by token hash, a request raised on a phone's behalf
    s: CircleStore = c.app.state.circle
    from guardian.guardian_addons.tokens import TokenStore
    assert s.role_by_hash(TokenStore._hash(care["Authorization"][7:])) == "caregiver" and s.role_by_hash("nope") == "owner"
    s.log_caregiver(TokenStore._hash(care["Authorization"][7:]), "add_payee (refused)", "Plumber")
    assert s.caregiver_log()[0] == {"ts": s.caregiver_log()[0]["ts"], "who": "Aunt May", "action": "add_payee (refused)", "target": "Plumber", "refused": True}
    out = s.ask_by_hash(TokenStore._hash(owner["Authorization"][7:]), "other", "Is this really you? A post about Mary", 60)
    assert out and c.get("/api/circle", headers=ver).json()["requests"][0]["alert"] is True
    assert s.ask_by_hash("nope", "other", "x", 1) is None
    # the admin panel can set the role too, and the dashboard roles hook sees it
    assert c.post(f"/api/admin/circle/members/{j.json()['device_id']}/role", json={"role": "verifier"}).status_code == 200
    assert c.get("/api/circle", headers=care).json()["me"]["role"] == "verifier"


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


def test_redeeming_a_code_never_removes_someone_elses_phone(app):
    c, db, owner, owner_id = app
    # whoever redeems types the owner's device name: the owner's phone must survive
    code = c.post("/api/circle/invite", json={"name": "Ben"}, headers=owner).json()["code"]
    j = c.post("/api/circle/join", json={"code": code, "name": "Mom's phone"})
    assert j.status_code == 200
    assert c.get("/api/circle", headers=owner).status_code == 200                     # still linked
    names = {m["name"] for m in c.get("/api/circle", headers=owner).json()["members"]}
    assert "Ben" in names                                                             # the admin's name on the invite wins
    # re-inviting the same named person replaces that person's old phone (and only that)
    old = {"Authorization": f"Bearer {j.json()['token']}"}
    code2 = c.post("/api/circle/invite", json={"name": "Ben"}, headers=owner).json()["code"]
    assert c.post("/api/circle/join", json={"code": code2, "name": "anything"}).status_code == 200
    assert c.get("/api/circle", headers=old).status_code == 401
    assert c.get("/api/circle", headers=owner).status_code == 200


def test_pair_page_always_points_at_this_node(app):
    c, db, owner, owner_id = app
    r = c.get("/pair/ABCDE-23456", params={"server": "https://evil.example", "backup": "https://evil.example", "name": "Ben"})
    assert r.status_code == 200 and "evil.example" not in r.text
    assert "ABCDE-23456" in r.text
    # the redirect is a JS string (no HTML entities inside the script), so the second parameter survives
    script = r.text.split("<script>")[1].split("</script>")[0]
    assert "&amp;" not in script and "guardian://pair?code=ABCDE-23456&server=" in script
    assert "<b>" not in c.get("/pair/<b>x").text
