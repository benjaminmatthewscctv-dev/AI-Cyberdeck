"""Area 4: remote-access interrupt — scoring, notify, payment-pause arming, dedupe, device-or-admin listing."""
import time

from features_harness import DEV, build
from guardian.guardian_features import computers, payment_pause
from guardian.guardian_features.computers import score_event
from guardian.guardian_features.store import Store

SENTINEL_EVENT = {"machine": "LAPTOP-R4UVUE36", "kind": "remote_tool", "tool": "anydesk", "signed": False,
                  "context": {"call_active": True, "suspicious_site_min": 4, "money_site": False}}


# ---------------- rules ----------------
def test_scores_follow_the_contract():
    assert score_event("remote_tool", False, {})[0] == 60
    assert score_event("remote_tool", False, {"call_active": True})[0] == 85
    assert score_event("remote_tool", False, {"call_active": True, "suspicious_site_min": 4})[0] == 100
    assert score_event("remote_tool", False, {"suspicious_site_min": 45})[0] == 60       # too long ago
    assert score_event("remote_tool", True, {})[0] < 60                                    # signed is softer
    assert score_event("accessibility_grant", None, {})[0] == 60                           # same as unsigned
    assert score_event("danger", None, {})[0] == 100
    assert score_event("screen_share", None, {"money_site": True})[0] == 100
    assert score_event("ended", None, {})[0] == 0 and score_event("user_started", None, {})[0] == 0


# ---------------- endpoint ----------------
def test_sentinel_event_interrupts_notifies_and_arms_pause(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, computers, extra_deps={"contact_of": lambda h: {"name": "Sarah", "phone": "256-555-0100"}})
    r = c.post("/api/f/computers/event", json=SENTINEL_EVENT, headers=DEV)
    assert r.status_code == 200
    body = r.json()
    assert body["score"] == 100 and body["interrupt"] is True
    assert body["contact"] == {"name": "Sarah", "phone": "256-555-0100"}
    assert "Sarah" in body["message"] and "anydesk" in body["message"]
    assert sent and sent[0][1] == "remote_access" and sent[0][3] is True                  # escalated
    # the household payment pause is armed for 24 h
    until = payment_pause.armed_until(store, "home")
    assert until and 23 * 3600 < until - time.time() <= 24 * 3600
    st = c.get("/api/f/pay/status", headers=DEV).json()
    assert st["armed_until"] == until and "remote-control" in st["reason"]
    # and assess() says stop while armed, whatever the answers
    a = payment_pause.assess({}, "card", "under_100", armed_reason=payment_pause.armed_reason(store, "home"))
    assert a["decision"] == "stop" and a["hard"] and a["reasons"][0] == payment_pause.REMOTE_REASON
    assert payment_pause.assess({}, "card", "under_100")["decision"] == "go"


def test_soft_event_does_not_interrupt_or_arm(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, computers)
    r = c.post("/api/f/computers/event", json={"machine": "DEN-PC", "kind": "remote_tool", "tool": "teamviewer", "signed": True},
               headers=DEV).json()
    assert r["score"] < 70 and r["interrupt"] is False
    assert r["contact"]["name"]                                                             # tolerates no contact_of
    assert sent and sent[0][3] is False
    assert payment_pause.armed_until(store, "home") is None
    assert c.get("/api/f/pay/status", headers=DEV).json() == {"armed_until": None, "reason": None}


def test_contact_of_returning_none_is_tolerated(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, computers, extra_deps={"contact_of": lambda h: None})
    r = c.post("/api/f/computers/event", json={"machine": "DEN-PC", "kind": "danger", "context": {"money_site": True}}, headers=DEV).json()
    assert r["score"] == 100 and r["interrupt"] and r["contact"]["name"] == "a family member" and r["contact"]["phone"] == ""


def test_dedupe_same_machine_kind_tool_within_10_minutes(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, computers)
    for _ in range(3):
        c.post("/api/f/computers/event", json=SENTINEL_EVENT, headers=DEV)
    assert len(sent) == 1
    c.post("/api/f/computers/event", json={**SENTINEL_EVENT, "tool": "rustdesk"}, headers=DEV)   # different tool: new alert
    assert len(sent) == 2


def test_list_clear_and_calm_kinds(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, computers)
    c.post("/api/f/computers/event", json=SENTINEL_EVENT, headers=DEV)
    rows = c.get("/api/f/computers", headers=DEV).json()["computers"]
    assert rows == [{**rows[0], "machine": "LAPTOP-R4UVUE36", "last_kind": "remote_tool", "score": 100, "cleared": False}]
    assert isinstance(rows[0]["last_event"], int)
    # the admin session (cookie only, no bearer) sees the same list
    assert admin.get("/api/f/computers").json()["computers"][0]["machine"] == "LAPTOP-R4UVUE36"
    assert c.get("/api/f/computers").status_code == 401
    # "ended" from the overlay clears the machine, score 0, no new alert
    n = len(sent)
    r = c.post("/api/f/computers/event", json={"machine": "LAPTOP-R4UVUE36", "kind": "ended", "tool": "anydesk"}, headers=DEV).json()
    assert r["score"] == 0 and r["interrupt"] is False and len(sent) == n
    row = c.get("/api/f/computers", headers=DEV).json()["computers"][0]
    assert row["cleared"] is True and row["score"] == 0 and row["last_kind"] == "ended"
    # explicit clear
    c.post("/api/f/computers/event", json={"machine": "DEN-PC", "kind": "screen_share", "tool": "chrome.exe"}, headers=DEV)
    assert admin.post("/api/f/computers/DEN-PC/clear").json()["cleared"] is True
    assert all(x["cleared"] for x in admin.get("/api/f/computers").json()["computers"])
    assert c.post("/api/f/computers/NOPE/clear", headers=DEV).status_code == 404


def test_bad_bodies(tmp_path):
    c, *_ = build(tmp_path, computers)
    assert c.post("/api/f/computers/event", json={"kind": "danger"}, headers=DEV).status_code == 400
    assert c.post("/api/f/computers/event", json={"machine": "x", "kind": "what"}, headers=DEV).status_code == 400
    assert c.post("/api/f/computers/event", json=SENTINEL_EVENT).status_code == 401


def test_summary_and_arming_helpers(tmp_path):
    store = Store(tmp_path / "s.db")
    store.ensure(computers.SCHEMA)
    assert payment_pause.armed_until(store, "home") is None                 # schema applied lazily
    u1 = payment_pause.arm(store, "home", 1)
    u2 = payment_pause.arm(store, "home", 24)
    assert u2 > u1 and payment_pause.arm(store, "home", 1) == u2             # never shortens
    payment_pause.disarm(store, "home")
    assert payment_pause.status(store, "home") == {"armed_until": None, "reason": None}
    assert computers.summary(store, "home") == {"computers": [], "payment_pause_armed_until": None}
