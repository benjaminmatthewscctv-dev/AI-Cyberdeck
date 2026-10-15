"""Area 3: SIM events, account health light, checklist, carrier numbers."""
import json
import time

from features_harness import DEV, build
from guardian.guardian_features import accounts
from guardian.guardian_features.store import Store


def test_sim_change_alerts_with_carrier_numbers(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, accounts)
    store.touch_device("moms-phone", label="Mom")
    r = c.post("/api/f/account/sim", json={"state": "changed", "carrier": "Verizon"}, headers=DEV).json()
    assert r["alerted"] is True
    assert r["carrier_numbers"] == {"AT&T": "800-331-0500", "Verizon": "800-922-0204", "T-Mobile": "800-937-8997"}
    assert "back of your bill" in r["note"] and r["advice"]
    assert sent == [("moms-phone", "sim_swap", "Mom's phone SIM changed unexpectedly. If they did not do this, call the carrier now.", True)]
    h = c.get("/api/f/account/health", headers=DEV).json()
    assert h["status"] == "red" and "Verizon" in h["next_action"] and "800-922-0204" in h["next_action"]
    assert h["sim_event"]["state"] == "changed"


def test_lost_service_only_alerts_on_wifi(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, accounts)
    r = c.post("/api/f/account/sim", json={"state": "lost_service", "had_wifi": False}, headers=DEV).json()
    assert r["alerted"] is False and not sent
    r = c.post("/api/f/account/sim", json={"state": "lost_service", "had_wifi": True}, headers=DEV).json()
    assert r["alerted"] is True and len(sent) == 1 and "lost service" in sent[0][2]
    assert c.post("/api/f/account/sim", json={"state": "restored"}, headers=DEV).json()["alerted"] is False
    assert c.post("/api/f/account/sim", json={"state": "eaten"}, headers=DEV).status_code == 400


def test_health_light_amber_then_green(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, accounts)
    h = c.get("/api/f/account/health", headers=DEV).json()
    assert h["status"] == "amber" and h["breaches"] == 0
    ids = [i["id"] for i in h["checklist"]]
    assert ids == ["port_out_pin", "authenticator", "carrier_account_pin", "email_recovery", "breach_password_changed"]
    assert h["next_action"] == h["checklist"][0]["text"]
    for i in ids[:4]:
        assert c.post("/api/f/account/checklist", json={"id": i, "done": True}, headers=DEV).json()["done"] is True
    h = c.get("/api/f/account/health", headers=DEV).json()
    assert h["status"] == "green"                                   # the breach item is not needed without a breach
    assert c.post("/api/f/account/checklist", json={"id": "nope", "done": True}, headers=DEV).status_code == 400


def test_breach_without_password_change_is_red(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, accounts)
    store.x("INSERT INTO breach_watch(email,device,known,last_check) VALUES(?,?,?,?)",
            ("mom@example.com", "moms-phone", json.dumps(["Adobe", "LinkedIn"]), int(time.time())))
    h = c.get("/api/f/account/health", headers=DEV).json()
    assert h["status"] == "red" and h["breaches"] == 2 and "password" in h["next_action"].lower()
    c.post("/api/f/account/checklist", json={"id": "breach_password_changed", "done": True}, headers=DEV)
    assert c.get("/api/f/account/health", headers=DEV).json()["status"] == "amber"


def test_summary_per_member(tmp_path):
    store = Store(tmp_path / "s.db")
    store.ensure(accounts.SCHEMA)
    store.touch_device("moms-phone")
    s = accounts.summary(store, "home")
    assert set(s["members"]) == {"moms-phone"} and s["members"]["moms-phone"]["status"] == "amber"
    assert s["members"]["moms-phone"]["next_action"]
