"""Part 3 #1/#3/#4: money events (buckets only), escalation rules, crypto-ATM arming, templates, authorised people."""
import time

from features_harness import DAD, DEV, build
from guardian.guardian_features import accounts, computers, moneywatch, payment_pause
from guardian.guardian_features.moneywatch import bucket_of, score_event
from guardian.guardian_features.store import Store


# ---------------- rules ----------------
def test_buckets_only():
    assert bucket_of(12) == "under_100" and bucket_of("$1,250.00") == "1000_4999" and bucket_of(99.99) == "under_100"
    assert bucket_of(100) == "100_999" and bucket_of(5000) == "5000_plus" and bucket_of(None) is None
    assert bucket_of("1000_4999") == "1000_4999" and bucket_of("lots") is None


def test_scores_follow_the_contract():
    # money out to someone new: only alarming right after a warning
    assert score_event("new_recipient", "out", "100_999", True, False, [], 0)[0] < 70
    s, reasons, arm = score_event("new_recipient", "out", "100_999", True, False, ["a payment check that said stop"], 0)
    assert s >= 70 and not arm and any("right after" in r for r in reasons)
    assert score_event("transfer", "in", None, True, False, ["x"], 0)[0] < 70                       # money coming in is fine
    # gift cards: >= $100 or >= 2 in a day
    assert score_event("gift_card", None, "under_100", False, False, [], 1)[0] < 70
    assert score_event("gift_card", None, "100_999", False, False, [], 1)[0] >= 70
    assert score_event("gift_card", None, "under_100", False, False, [], 2)[0] >= 70
    # crypto ATM: only with a call going on, and that arms the pause
    assert score_event("crypto_atm_nearby", None, None, False, False, [], 0) [0] < 70
    s, _, arm = score_event("crypto_atm_nearby", None, None, False, True, [], 0)
    assert s >= 70 and arm
    assert score_event("login", None, None, False, False, [], 0)[0] == 0


# ---------------- endpoint ----------------
def test_new_recipient_after_a_computer_warning_escalates(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, computers, moneywatch)
    store.touch_device("moms-phone", label="Mom")
    quiet = c.post("/api/f/money/event", json={"source": "bank", "app": "com.chase.sig.android", "kind": "new_recipient",
                                                "amount": 400, "direction": "out"}, headers=DEV).json()
    assert quiet["escalated"] is False and quiet["amount_bucket"] == "100_999" and not sent
    # a remote-control session on the family PC (score 100) ...
    c.post("/api/f/computers/event", json={"machine": "DEN-PC", "kind": "danger"}, headers=DEV)
    sent.clear()
    r = c.post("/api/f/money/event", json={"source": "p2p", "app": "com.zellepay.zelle", "kind": "transfer", "amount": "$2,500",
                                            "direction": "out", "recipient_new": True}, headers=DEV).json()
    assert r["escalated"] is True and r["score"] >= 70
    assert sent and sent[-1][1] == "money" and sent[-1][3] is True
    assert sent[-1][2].startswith("Money is leaving to someone new right after a scam warning.") and "Mom's" in sent[-1][2]
    assert "$" not in r["reasons"][0] or "between" in " ".join(r["reasons"])              # no exact amount anywhere
    # stored as a bucket only, no payee, no account
    row = store.q("SELECT * FROM money_events ORDER BY id DESC LIMIT 1")[0]
    assert row["amount_bucket"] == "1000_4999" and set(row.keys()) >= {"source", "kind", "flags"} and "2500" not in str(dict(row))


def test_payment_pause_stop_and_sim_event_count_as_warnings(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, accounts, moneywatch)
    store.log_check("moms-phone", "payment_pause", {"score": 100, "level": "stop", "category": "payment_gift_card"})
    assert "a payment check that said stop" in moneywatch.recent_warnings(store, "home", "moms-phone")
    c.post("/api/f/account/sim", json={"state": "changed", "carrier": "Verizon"}, headers=DAD)
    assert "a SIM change on a family phone" in moneywatch.recent_warnings(store, "home", "moms-phone")
    # a flagged call in the last 24 h (habit counts keep the hour)
    store.x("INSERT INTO habit_counts(device,kind,hour_ts,n) VALUES(?,?,?,1)", ("moms-phone", "call_flagged", int(time.time()) - 3 * 3600))
    assert "a call from a number other people reported as a scam" in moneywatch.recent_warnings(store, "home", "moms-phone")
    assert moneywatch.recent_warnings(store, "home", "kids-phone") == ["a SIM change on a family phone"]  # household-wide ones only


def test_gift_cards(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, moneywatch)
    r = c.post("/api/f/money/event", json={"source": "retailer", "app": "com.walmart.android", "kind": "gift_card", "amount": 50}, headers=DEV).json()
    assert r["escalated"] is False and not sent
    r = c.post("/api/f/money/event", json={"source": "retailer", "app": "com.target.ui", "kind": "gift_card", "amount": 25}, headers=DEV).json()
    assert r["escalated"] is True and "2 gift cards" in " ".join(r["reasons"]) and len(sent) == 1
    assert "gift card" in sent[0][2] and "2 today" in sent[0][2]
    c2, _, store2, sent2, *_ = build(tmp_path / "b", moneywatch)
    r = c2.post("/api/f/money/event", json={"source": "retailer", "kind": "gift_card", "amount": 500}, headers=DEV).json()
    assert r["escalated"] is True and len(sent2) == 1 and "between $100 and $999" in " ".join(r["reasons"])


def test_crypto_atm_during_a_call_arms_the_pause(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, computers, moneywatch)
    r = c.post("/api/f/money/event", json={"source": "atm", "kind": "crypto_atm_nearby"}, headers=DEV).json()
    assert r["escalated"] is False and r["payment_pause_armed_until"] is None
    r = c.post("/api/f/money/event", json={"source": "atm", "kind": "crypto_atm_nearby", "call_active": True}, headers=DEV).json()
    assert r["escalated"] is True and sent and sent[-1][3] is True and "crypto ATM" in sent[-1][2]
    until = payment_pause.armed_until(store, "home")
    assert until and 23 * 3600 < until - time.time() <= 24 * 3600 and r["payment_pause_armed_until"] == until
    st = c.get("/api/f/pay/status", headers=DEV).json()
    assert st["reason"] == moneywatch.ATM_REASON
    assert payment_pause.assess({}, "card", "under_100", armed_reason=payment_pause.armed_reason(store, "home"))["decision"] == "stop"
    assert "Stop" in r["advice"]


def test_templates_and_events_list(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, moneywatch)
    t = c.get("/api/f/money/templates", headers=DEV).json()
    apps = t["apps"]
    for pkg in ("com.fifththird.mobilebanking", "com.chase.sig.android", "com.infonow.bofa", "com.regions.mobbanking",
                "com.wf.wellsfargomobile", "com.konylabs.capitalone", "com.paypal.android.p2pmobile", "com.venmo",
                "com.squareup.cash", "com.zellepay.zelle", "com.walmart.android", "com.target.ui", "com.cvs.launchers.cvs",
                "com.usablenet.mobile.walgreen", "com.kroger.mobile"):
        assert pkg in apps and apps[pkg]["amount"] and apps[pkg]["source"] in moneywatch.SOURCES
    assert apps["com.fifththird.mobilebanking"]["recipient_new"] and apps["com.walmart.android"]["gift_card"]
    assert {"Bitcoin Depot", "Coinhub", "CoinFlip", "Bitstop"} <= set(t["atm_operators"]) and any("Athena" in x for x in t["atm_operators"])
    assert t["buckets"] == ["under_100", "100_999", "1000_4999", "5000_plus"] and t["version"]
    # admin can read templates too; a stranger cannot
    assert admin.get("/api/f/money/templates").status_code == 200 and c.get("/api/f/money/templates").status_code == 401
    c.post("/api/f/money/event", json={"source": "bank", "kind": "login"}, headers=DEV)
    c.post("/api/f/money/event", json={"source": "retailer", "kind": "gift_card", "amount": 250}, headers=DEV)
    body = c.get("/api/f/money/events", headers=DEV).json()
    assert body["week"] == {"events": 2, "escalations": 1}
    ev = body["events"]
    assert len(ev) == 2 and ev[0]["kind"] == "gift_card" and ev[1]["kind"] == "login"                        # newest first
    assert set(ev[0]) == {"ts", "source", "kind", "amount_bucket", "direction", "score", "escalated", "flags"}
    assert ev[0]["flags"] == {"recipient_new": False, "call_active": False, "warnings": []} and ev[0]["amount_bucket"] == "100_999"
    assert admin.get("/api/f/money/events").json()["week"]["events"] == 2
    for _ in range(25):
        c.post("/api/f/money/event", json={"source": "bank", "kind": "login"}, headers=DEV)
    assert len(c.get("/api/f/money/events", headers=DEV).json()["events"]) == 20                                  # capped


def test_bad_bodies(tmp_path):
    c, *_ = build(tmp_path, moneywatch)
    assert c.post("/api/f/money/event", json={"source": "bank", "kind": "nope"}, headers=DEV).status_code == 400
    assert c.post("/api/f/money/event", json={"source": "pigeon", "kind": "login"}, headers=DEV).status_code == 400
    assert c.post("/api/f/money/event", json={"source": "bank", "kind": "transfer", "direction": "sideways"}, headers=DEV).status_code == 400
    assert c.post("/api/f/money/event", json={"source": "bank", "kind": "login"}).status_code == 401


# ---------------- #4 authorised people ----------------
def test_authorised_people_notify_every_verifier(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, moneywatch,
                                          extra_deps={"roles_of": lambda h: {"moms-phone": "owner", "dads-phone": "verifier", "sis-phone": "verifier"}})
    store.touch_device("moms-phone", label="Mom")
    assert c.get("/api/f/money/authorised", headers=DEV).json()["people"] == []
    r = c.post("/api/f/money/authorised", json={"name": "Sarah Jones", "role": "poa", "added_by": "Mom"}, headers=DEV).json()
    assert r["ok"] and r["role_text"] == "power of attorney"
    assert [s[0] for s in sent] == ["dads-phone", "sis-phone"] and all(s[1] == "money_access" for s in sent)
    assert sent[0][2].startswith("A new person was given access to Mom's money: Sarah Jones (power of attorney)")
    people = c.get("/api/f/money/authorised", headers=DEV).json()["people"]
    assert len(people) == 1 and people[0]["name"] == "Sarah Jones" and people[0]["added_by"] == "Mom"
    assert admin.get("/api/f/money/authorised").json()["people"][0]["id"] == people[0]["id"]
    assert c.post("/api/f/money/authorised", json={"name": "", "role": "poa"}, headers=DEV).status_code == 400
    assert c.post("/api/f/money/authorised", json={"name": "X", "role": "boss"}, headers=DEV).status_code == 400
    assert admin.delete(f"/api/f/money/authorised/{people[0]['id']}").json()["ok"]
    assert c.delete(f"/api/f/money/authorised/{people[0]['id']}", headers=DEV).status_code == 404
    assert c.get("/api/f/money/authorised", headers=DEV).json()["people"] == []


def test_authorised_without_roles_falls_back_to_the_poster(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, moneywatch)
    c.post("/api/f/money/authorised", json={"name": "Bob", "role": "caregiver_card"}, headers=DEV)
    assert len(sent) == 1 and sent[0][0] == "moms-phone" and "a family member's money" in sent[0][2]


def test_summary(tmp_path):
    store = Store(tmp_path / "s.db")
    store.ensure(moneywatch.SCHEMA)
    assert moneywatch.summary(store, "home") == {"events_week": 0, "escalations_week": 0, "authorised": 0, "payment_pause_armed_until": None}
    moneywatch.record_event(store, "home", "moms-phone", {"source": "retailer", "kind": "gift_card", "amount": 300})
    moneywatch.add_authorised(store, "home", "Sarah", "joint", None)
    s = moneywatch.summary(store, "home")
    assert s["events_week"] == 1 and s["escalations_week"] == 1 and s["authorised"] == 1
