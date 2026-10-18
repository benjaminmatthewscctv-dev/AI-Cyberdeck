"""people.py: profile-cloning watch (#7), the caregiver guard and log (#23), family drills (#27), transparency (#32)."""
import asyncio
import time

import pytest

from features_harness import DAD, DEV, KID, build
from guardian.guardian_features import assurance, docs, kids, people

CARE = {"Authorization": "Bearer aunts-phone"}
ROLES = {"moms-phone": "owner", "dads-phone": "verifier", "aunts-phone": "caregiver"}
DAY = 86400


def _build(tmp_path, *mods, **extra):
    deps = {"roles_of": lambda h: dict(ROLES)}
    deps.update(extra)
    return build(tmp_path, *mods, extra_deps=deps)


# ---------------- #7 profile-cloning watch ----------------
class FakeWatch:
    def __init__(self, items):
        self._items = items

    def find(self, terms, days=8, tier=None, limit=50):
        return [i for i in self._items if all(t.lower() in (i["title"] + " " + i.get("excerpt", "")).lower() for t in terms)]


def test_watch_needs_consent_and_own_name_and_can_be_removed(tmp_path):
    c, admin, store, sent, deps, _ = _build(tmp_path, people)
    assert c.post("/api/f/people/watch", json={"display_name": "Mary Ellen", "town": "Huntsville"}, headers=DEV).status_code == 400
    assert c.post("/api/f/people/watch", json={"display_name": "M", "town": "Huntsville", "consent": True}, headers=DEV).status_code == 400
    r = c.post("/api/f/people/watch", json={"display_name": " Mary  Ellen ", "town": "Huntsville", "consent": True}, headers=DEV).json()
    assert r["watching"] and r["term"] == "Mary Ellen Huntsville" and r["search_available"] is False and "once a week" in r["message"]
    g = c.get("/api/f/people/watch", headers=DEV).json()
    assert g["watching"] and g["consent"] is True and g["display_name"] == "Mary Ellen" and g["town"] == "Huntsville"
    assert g["hits_30d"] == 0 and g["last_scan"] is None
    assert "not available" in g["note"]                                                   # no search hook on this node
    assert c.get("/api/f/people/watch", headers=DAD).json() | {"consent": False} == c.get("/api/f/people/watch", headers=DAD).json()
    assert c.delete("/api/f/people/watch", headers=DEV).json()["watching"] is False
    assert c.get("/api/f/people/watch", headers=DEV).json() == {"watching": False, "consent": False, "search_available": False,
                                                                 "how": c.get("/api/f/people/watch", headers=DEV).json()["how"]}
    # the same switch turns it off (consent: false), deleting any hits
    c.post("/api/f/people/watch", json={"display_name": "Mary Ellen", "town": "Huntsville", "consent": True}, headers=DEV)
    store.x("INSERT INTO people_watch_hits(device,household,ts,source,title,link) VALUES(?,?,?,?,?,?)", ("moms-phone", "home", int(time.time()), "s", "t", "l"))
    off = c.post("/api/f/people/watch", json={"consent": False}, headers=DEV).json()
    assert off == {"watching": False, "consent": False, "message": off["message"]} and "deleted" in off["message"]
    assert store.q("SELECT COUNT(*) n FROM people_watch_hits")[0]["n"] == 0 and store.q("SELECT COUNT(*) n FROM people_watch")[0]["n"] == 0
    assert c.post("/api/f/people/watch", json={"display_name": "x", "town": "y", "consent": True}).status_code == 401


def test_scan_finds_impersonation_posts_and_asks_the_circle(tmp_path):
    items = [{"title": "Fake account pretending to be Mary Ellen asking friends for money", "link": "https://forum.example/p/1", "label": "Reddit r/Scams (new posts)", "excerpt": ""},
             {"title": "Mary Ellen's bake sale this Saturday", "link": "https://forum.example/p/2", "label": "Reddit r/Scams (new posts)", "excerpt": ""},
             {"title": "Someone cloned my profile", "link": "https://forum.example/p/3", "label": "news", "excerpt": "no name here"}]
    asked = []

    async def search(q):
        assert q == '"Mary Ellen" Huntsville'
        return [{"title": "Is this really Mary Ellen from Huntsville? Profile asking for gift cards", "link": "https://social.example/u/99", "snippet": ""},
                {"title": "Mary Ellen", "link": "https://unrelated.example", "snippet": "a recipe"}]

    async def circle_ask(device, kind, summary, score):
        asked.append((device, kind, summary, score))

    c, admin, store, sent, deps, _ = _build(tmp_path, people, watch=FakeWatch(items), search=search, circle_ask=circle_ask)
    c.post("/api/f/people/watch", json={"display_name": "Mary Ellen", "town": "Huntsville", "consent": True}, headers=DEV)
    assert c.get("/api/f/people/watch", headers=DEV).json()["search_available"] is True
    r = admin.post("/api/f/people/watch/scan").json()
    assert r == {"scanned": 1, "hits": 2}                                                 # the bake sale and the recipe are not hits
    assert len(asked) == 2 and all(a[0] == "moms-phone" and a[1] == "other" and a[2].startswith("Is this really you?") for a in asked)
    assert not sent                                                                        # the circle request replaced the push
    g = c.get("/api/f/people/watch", headers=DEV).json()
    assert g["hits_30d"] == 2 and {h["link"] for h in g["recent"]} == {"https://forum.example/p/1", "https://social.example/u/99"}
    assert g["last_scan"]
    # the same posts are never reported twice; without a circle hook the hit is an escalated push to the person
    assert admin.post("/api/f/people/watch/scan").json() == {"scanned": 1, "hits": 0}
    deps.pop("circle_ask")
    items.append({"title": "Impersonating Mary Ellen on Marketplace", "link": "https://forum.example/p/4", "label": "Reddit", "excerpt": ""})
    assert c.post("/api/f/people/watch/scan", headers=DEV).json()["hits"] == 1
    assert sent and sent[-1][0] == "moms-phone" and sent[-1][1] == "impersonation" and sent[-1][3] is True
    # the weekly cadence: a scan that is not forced waits seven days
    assert asyncio.run(people.scan(store, deps, "home")) == {"scanned": 0, "hits": 0}
    store.x("UPDATE people_watch SET last_scan=?", (int(time.time()) - 8 * DAY,))
    assert asyncio.run(people.scan(store, deps, "home"))["scanned"] == 1


def test_watch_find_in_the_real_watch_store(tmp_path):
    import os
    os.environ["GUARDIAN_NODE_NAME"] = f"node-{tmp_path.name}"
    from tests.test_api import client as _c, login
    c, db = _c.__wrapped__(tmp_path)
    login(c)
    w = c.app.state.watch
    now = time.time()
    w.conn.execute("INSERT INTO watch_items(source,guid,tier,title,link,published,excerpt,topics,fetched_at) VALUES (?,?,?,?,?,?,?,?,?)",
                   ("reddit_scams", "g1", "community", "Fake profile of Mary Ellen asking for money", "https://r.example/1", now - 100, "", "[]", now))
    w.conn.execute("INSERT INTO watch_items(source,guid,tier,title,link,published,excerpt,topics,fetched_at) VALUES (?,?,?,?,?,?,?,?,?)",
                   ("reddit_scams", "g2", "community", "Unrelated", "https://r.example/2", now - 100, "", "[]", now))
    w.conn.commit()
    found = w.find(["mary ellen"])
    assert [f["link"] for f in found] == ["https://r.example/1"] and found[0]["label"].startswith("Reddit")
    assert w.find([]) == [] and w.find(["nobody"]) == []


# ---------------- #23 caregiver guard + log ----------------
def test_caregiver_guard_blocks_only_caregivers_and_logs(tmp_path):
    c, admin, store, sent, deps, _ = _build(tmp_path, docs, people)
    # a caregiver may read the payee list but never change it (docs.py attaches the guard)
    assert c.post("/api/f/payees", json={"name": "Huntsville Utilities"}, headers=DAD).status_code == 200
    pid = c.get("/api/f/payees", headers=CARE).json()["payees"][0]["id"]
    r = c.post("/api/f/payees", json={"name": "Plumber"}, headers=CARE)
    assert r.status_code == 403 and "caregiver" in r.json()["detail"].lower() and "verifier" in r.json()["detail"]
    assert c.delete(f"/api/f/payees/{pid}", headers=CARE).status_code == 403
    assert [p["name"] for p in c.get("/api/f/payees", headers=DEV).json()["payees"]] == ["Huntsville Utilities"]
    assert c.delete(f"/api/f/payees/{pid}", headers=DEV).status_code == 200                   # the owner still can
    # every refused attempt is on the log, which verifiers, the owner and the admin see and the caregiver does not
    log = c.get("/api/f/people/caregiver_log", headers=DAD).json()
    assert [(e["action"], e["refused"]) for e in log["entries"]] == [("remove_payee", True), ("add_payee", True)]
    assert [e["action"] for e in log["log"]] == ["remove_payee (refused)", "add_payee (refused)"]
    assert set(log["log"][0]) == {"ts", "device", "action", "target"} and log["log"][0]["device"] == "a family member"
    assert log["caregivers"][0]["device"] == "aunts-phone" and "decide_hold" in log["barred"]
    assert admin.get("/api/f/people/caregiver_log").json()["entries"][0]["device"] == "aunts-phone"
    assert c.get("/api/f/people/caregiver_log", headers=DEV).status_code == 200
    assert c.get("/api/f/people/caregiver_log", headers=CARE).status_code == 403
    assert c.get("/api/f/people/caregiver_log").status_code == 401


def test_caregiver_guard_as_a_standalone_dependency_and_the_circle_hook(tmp_path):
    from fastapi import Depends
    forwarded = []
    c, admin, store, sent, deps, _ = _build(tmp_path, people, caregiver_log=lambda d, a, t: forwarded.append((d, a, t)))
    guard = people.caregiver_guard(deps, "set_member_type")
    logged = people.caregiver_logged(deps, "read_computers")

    @deps["app"].post("/x/type")
    async def set_type(device=Depends(guard)):
        return {"device": device}

    @deps["app"].get("/x/computers")
    async def read(device=Depends(logged)):
        return {"device": device}

    assert c.post("/x/type", headers=CARE).status_code == 403
    assert c.post("/x/type", headers=DAD).json() == {"device": "dads-phone"}
    assert c.post("/x/type").json() == {"device": None}                                        # not a device: the route's own auth decides
    assert c.get("/x/computers", headers=CARE).json() == {"device": "aunts-phone"}             # a read is allowed and written down
    assert c.get("/x/computers", headers=DEV).json() == {"device": "moms-phone"}
    entries = people.caregiver_log(store, "home")
    assert [(e["action"], e["refused"]) for e in entries] == [("read_computers", False), ("set_member_type", True)]
    assert forwarded == [("aunts-phone", "set_member_type (refused)", None), ("aunts-phone", "read_computers", None)]
    assert people.role_of(deps, None) == "admin" and people.role_of(deps, "stranger") == "owner"


def test_caregiver_money_pattern_alerts_verifiers_once_a_week(tmp_path):
    c, admin, store, sent, deps, _ = _build(tmp_path, people)
    assert people.caregiver_money_pattern(store, deps, "home") == []                           # no moneywatch table: nothing
    store.ensure("CREATE TABLE IF NOT EXISTS money_events (device TEXT, ts INTEGER, source TEXT, kind TEXT, amount_bucket TEXT, flags TEXT)")
    now = int(time.time())
    for i in range(2):
        store.x("INSERT INTO money_events VALUES(?,?,?,?,?,?)", ("aunts-phone", now - i * 3600, "p2p", "new_recipient", "100_999", ""))
    store.x("INSERT INTO money_events VALUES(?,?,?,?,?,?)", ("moms-phone", now, "p2p", "new_recipient", "100_999", ""))
    assert people.caregiver_money_pattern(store, deps, "home") == []                           # two is not a pattern; Mom is not a caregiver
    store.x("INSERT INTO money_events VALUES(?,?,?,?,?,?)", ("aunts-phone", now - 2 * DAY, "bank", "new_recipient", "1000_4999", ""))
    store.x("INSERT INTO money_events VALUES(?,?,?,?,?,?)", ("aunts-phone", now - 9 * DAY, "bank", "new_recipient", "1000_4999", ""))
    assert people.caregiver_money_pattern(store, deps, "home") == [{"device": "aunts-phone", "new_recipients": 3}]
    assert asyncio.run(people.alert_caregiver_pattern(store, deps, "home")) == 1
    assert sent == [("dads-phone", "caregiver_pattern", sent[0][2], True)] and "3 new people" in sent[0][2]
    assert asyncio.run(people.alert_caregiver_pattern(store, deps, "home")) == 0                # once a week, not every hour
    worker = _[0]
    assert asyncio.run(worker.tick()) == {"scanned": 0, "hits": 0, "caregiver_alerts": 0}


# ---------------- #27 family drills ----------------
def test_drill_scripts_are_in_person_and_never_sent(tmp_path):
    c, admin, store, sent, deps, _ = _build(tmp_path, people)
    s = c.get("/api/f/drill/scripts", headers=DAD).json()
    assert [x["id"] for x in s["scripts"]] == ["grandchild_text", "bank_fraud_call", "irs_letter"]
    assert {x["channel"] for x in s["scripts"]} == {"text", "call", "letter"}
    for x in s["scripts"]:
        assert x["script"] and x["tells"] and x["good_answer"] and "never sends" in x["in_person"].lower()
    assert any("never sends a scam" in r for r in s["rules"]) and s["consent_needed"] is True
    assert c.get("/api/f/drill/scripts").status_code == 401 and admin.get("/api/f/drill/scripts").status_code == 200
    import inspect
    src = inspect.getsource(people)
    assert "notify" not in inspect.getsource(people.start_drill) and "notify" not in inspect.getsource(people.record_result)
    assert "sms" not in src.lower().replace("text message", "")                               # nothing in the module sends a message


def test_drill_needs_the_members_own_consent_and_a_verifier(tmp_path):
    c, admin, store, sent, deps, _ = _build(tmp_path, people, linked_devices=lambda h: [{"device": "moms-phone", "kind": "phone", "name": "Mary Ellen"}])
    store.touch_device("moms-phone", label="Mom")
    assert c.get("/api/f/drill/consent", headers=DEV).json() == {"on": False, "drill_consent": False}
    r = c.post("/api/f/drill/start", json={"script": "grandchild_text", "member": "moms-phone"}, headers=DAD)
    assert r.status_code == 409 and "Mom" in r.json()["detail"] and "own phone" in r.json()["detail"]
    # only the member's own phone can consent; the verifier cannot do it for them
    assert c.post("/api/f/drill/consent", json={"on": True}, headers=DAD).json()["on"] is True
    assert c.post("/api/f/drill/start", json={"script": "grandchild_text", "member": "moms-phone"}, headers=DAD).status_code == 409
    ok = c.post("/api/f/drill/consent", json={"on": True}, headers=DEV).json()
    assert ok["on"] is True and ok["drill_consent"] is True and "in person" in ok["message"]
    assert c.get("/api/f/drill/consent", headers=DEV).json() == {"on": True, "drill_consent": True}
    # the owner and a caregiver cannot run one; a verifier and the admin can
    assert c.post("/api/f/drill/start", json={"script": "grandchild_text", "member": "moms-phone"}, headers=KID).status_code == 403
    assert c.post("/api/f/drill/start", json={"script": "grandchild_text", "member": "moms-phone"}, headers=CARE).status_code == 403
    assert c.post("/api/f/drill/start", json={"script": "nope", "member": "moms-phone"}, headers=DAD).status_code == 400
    assert c.post("/api/f/drill/start", json={"script": "grandchild_text", "member": "dads-phone"}, headers=DAD).status_code == 400
    assert c.post("/api/f/drill/start", json={"script": "grandchild_text", "member": "Cousin Vinny"}, headers=DAD).status_code == 404
    assert c.post("/api/f/drill/start", json={"script": "grandchild_text", "member": ""}, headers=DAD).status_code == 400
    # the member may be named the way the Circle screen shows them (label, or the linked phone's name)
    r = c.post("/api/f/drill/start", json={"script": "bank_fraud_call", "member": "mom"}, headers=DAD).json()
    assert r["member"] == "moms-phone" and r["member_name"] == "Mom" and r["member_label"] == "Mom"
    assert r["script"]["id"] == "bank_fraud_call" and "Marcus" in r["script_text"] and r["script_text"] == r["script"]["script"]
    assert r["tells"] and r["good_answer"] and "never sends" in r["in_person"]
    assert r["outcomes"] == ["checked_with_circle", "used_safe_word", "ignored", "fell_for_it"]
    assert people.resolve_member(store, deps, "home", "Mary Ellen") == "moms-phone"
    assert c.post("/api/f/drill/result", json={"script": "bank_fraud_call", "member": "moms-phone", "outcome": "shrugged"}, headers=DAD).status_code == 400
    res = c.post("/api/f/drill/result", json={"script": "bank_fraud_call", "member": "Mom", "outcome": "used_safe_word"}, headers=DAD).json()
    assert res["ok"] and res["passed"] and res["drill_id"] == r["drill_id"] and "safe word" in res["message"]
    row = store.q("SELECT * FROM family_drills")[0]
    assert row["outcome"] == "used_safe_word" and row["verifier"] == "dads-phone" and row["member"] == "moms-phone"
    fell = admin.post("/api/f/drill/result", json={"script": "irs_letter", "member": "moms-phone", "outcome": "fell_for_it"}).json()
    assert fell["passed"] is False and "No blame" in fell["message"]
    assert not sent                                                                            # a drill never pushes anything to anyone
    st = c.get("/api/f/drill/status", headers=DEV).json()
    assert st["drills_90d"] == 2 and st["outcomes_90d"] == {"used_safe_word": 1, "fell_for_it": 1} and st["due"] is False
    assert st["consented"] == ["dads-phone", "moms-phone"] and st["reminder"] is None
    # switching off from the member's own phone
    assert c.post("/api/f/drill/consent", json={"on": False}, headers=DEV).json()["drill_consent"] is False
    assert c.post("/api/f/drill/start", json={"script": "irs_letter", "member": "moms-phone"}, headers=DAD).status_code == 409


def test_quarterly_reminder_for_the_brief(tmp_path):
    c, admin, store, sent, deps, _ = _build(tmp_path, people)
    st = people.drill_status(store, "home")
    assert st["due"] and "not switched on" in st["reminder"] and people.drill_reminder(store, "home") is None
    c.post("/api/f/drill/consent", json={"on": True}, headers=DEV)
    assert "Time for a family drill" in people.drill_reminder(store, "home")
    store.x("INSERT INTO family_drills(household,member,verifier,script,started,outcome,result_ts) VALUES(?,?,?,?,?,?,?)",
            ("home", "moms-phone", "dads-phone", "irs_letter", int(time.time()) - 10 * DAY, "ignored", int(time.time()) - 10 * DAY))
    assert people.drill_reminder(store, "home") is None
    store.x("UPDATE family_drills SET started=started-?, result_ts=result_ts-?", (100 * DAY, 100 * DAY))
    assert "Time for a family drill" in people.drill_reminder(store, "home")
    assert people.summary(store, "home")["drills"]["due"] is True


# ---------------- #32 transparency ----------------
class FakeCats:
    def totals(self, days=7):
        assert days == 30
        return {"ads": 410, "adult": 0, "gaming_scams": 12}


def test_transparency_report(tmp_path):
    c, admin, store, sent, deps, _ = _build(tmp_path, docs, kids, assurance, people, categories=FakeCats(),
                                            holds_stats=lambda days: {"decided": 4, "approved": 1, "denied": 3})
    now = int(time.time())
    store.log_check("moms-phone", "check", {"score": 80, "level": "scam_likely", "category": "gift_card"})
    store.log_check("moms-phone", "docs", {"score": 10, "level": "looks_ok", "category": "document"})
    store.x("INSERT INTO checks(device,ts,feature,score,canary) VALUES(?,?,?,?,1)", ("canary:1", now, "check", 90))
    assurance.record(store, "moms-phone", "payment", "A payment was paused", assurance.VERIFIED, "hard evidence", True)
    assurance.record(store, "moms-phone", "habits", "Unusual activity", assurance.REFUTED, "ordinary explanation", False)
    assurance.record(store, "moms-phone", "habits", "Unusual activity", assurance.CONDITIONAL, "no reader", True)
    store.x("INSERT INTO family_drills(household,member,verifier,script,started,outcome,result_ts) VALUES(?,?,?,?,?,?,?)",
            ("home", "moms-phone", "dads-phone", "irs_letter", now, "ignored", now))
    t = c.get("/api/f/transparency", headers=DEV).json()
    assert t["days"] == 30 and t["blocked_by_category"] == {"ads": 410, "adult": 0, "gaming_scams": 12} == t["blocked"]
    assert t["holds"] == {"decided": 4, "approved": 1, "denied": 3}
    assert t["alerts"] == {"pushed": 2, "verified": 1, "conditional": 1, "refuted": 1, "total": 3}
    assert t["checks_by_kind"] == {"check": 1, "docs": 1} == t["checks"]                       # the canary row is not counted
    assert t["stores"] == t["retention"]
    assert t["drills"] == {"run": 1, "outcomes": {"ignored": 1}}
    assert t["caregiver"]["phones"] == 1 and t["people_watch"] == {"watching": 0, "hits": 0}
    names = [r["store"] for r in t["retention"]]
    assert "Court ledger" in names and "Kids" in names and all(r["what"] and r["kept_for"] for r in t["retention"])
    assert any("30 days" in r["kept_for"] for r in t["retention"] if r["store"] == "Court ledger")
    assert t["plain"][0].startswith("In the last 30 days Guardian ran 2 checks") and "1 alert was refuted" in t["plain"][1]
    assert "422 website lookups" in t["plain"][2] and "does not keep your messages" in t["plain"][-1]
    assert admin.get("/api/f/transparency").status_code == 200 and c.get("/api/f/transparency").status_code == 401
    # a caregiver may read it too
    assert c.get("/api/f/transparency", headers=CARE).status_code == 200
    # without the optional hooks the report still answers
    deps.pop("categories"); deps.pop("holds_stats")
    t = c.get("/api/f/transparency", headers=DEV).json()
    assert t["blocked_by_category"] is None and t["holds"] is None and "not available" in t["plain"][2]


def test_purge_keeps_the_promised_windows(tmp_path):
    c, admin, store, sent, deps, _ = _build(tmp_path, assurance, people)
    now = int(time.time())
    store.x("INSERT INTO people_watch_hits(device,household,ts,source,title,link) VALUES(?,?,?,?,?,?)", ("moms-phone", "home", now - 31 * DAY, "s", "t", "l"))
    store.x("INSERT INTO people_watch_hits(device,household,ts,source,title,link) VALUES(?,?,?,?,?,?)", ("moms-phone", "home", now - 2 * DAY, "s", "t", "l2"))
    store.x("INSERT INTO caregiver_actions(ts,household,device,action) VALUES(?,?,?,?)", (now - 91 * DAY, "home", "aunts-phone", "x"))
    assurance.record(store, "moms-phone", "c", "old", assurance.VERIFIED, "b", True)
    store.x("UPDATE court_ledger SET ts=?", (now - 31 * DAY,))
    store.log_check("moms-phone", "check", {"score": 1})
    store.x("UPDATE checks SET ts=?", (now - 91 * DAY,))
    people.purge(store)
    assert store.q("SELECT COUNT(*) n FROM people_watch_hits")[0]["n"] == 1
    assert store.q("SELECT COUNT(*) n FROM caregiver_actions")[0]["n"] == 0
    assert store.q("SELECT COUNT(*) n FROM court_ledger")[0]["n"] == 0
    assert store.q("SELECT COUNT(*) n FROM checks")[0]["n"] == 0


def test_summary_and_mount_handle(tmp_path):
    c, admin, store, sent, deps, results = _build(tmp_path, people)
    worker = results[0]
    assert hasattr(worker, "start") and hasattr(worker, "stop") and "/api/f/transparency" in worker.routes
    c.post("/api/f/people/watch", json={"display_name": "Mary Ellen", "town": "Huntsville", "consent": True}, headers=DEV)
    s = people.summary(store, "home")
    assert s["watching"] == 1 and s["caregivers"] == 1 and s["caregiver_actions_7d"] == 0 and "drills" in s
    assert worker.households() == ["home"]


# ---------------- Guardian 2 (Part 4): retention + approvals by level ----------------
def test_transparency_lists_guardian_2_retention_and_counts_approvals_by_level(tmp_path):
    c, admin, store, sent, deps, _ = _build(tmp_path, assurance, people)
    t = c.get("/api/f/transparency", headers=DEV).json()
    keep = {r["store"]: r["kept_for"] for r in t["retention"]}
    assert keep["Purchase records"] == "13 months" and keep["Approval tokens"].startswith("1 day")
    assert keep["Assistant (agent) tokens"] == "until the assistant is revoked" and keep["Card controls"] == "until the card is removed"
    purchase = [r for r in t["retention"] if r["store"] == "Purchase records"][0]["what"]
    assert "amount" in purchase and "Never a card or account number" in purchase
    assert t["approvals"] is None and not any("Purchases checked" in p for p in t["plain"])        # purchases.py not installed
    now = int(time.time())
    store.x("CREATE TABLE purchase_requests (id TEXT PRIMARY KEY, household TEXT, member TEXT, ts INTEGER, level TEXT, decision TEXT)")
    for i, (lvl, age, member, hh) in enumerate([("auto", 1, "moms-phone", "home"), ("notify", 2, "moms-phone", "home"),
                                                ("notify", 3, "dads-phone", "home"), ("family", 4, "moms-phone", "home"),
                                                ("block", 5, "moms-phone", "home"), ("confirm", 40, "moms-phone", "home"),   # too old
                                                ("block", 1, "canary:ab12", "home"),                                          # a drill row
                                                ("auto", 1, "x-phone", "other")]):                                            # other home
        store.x("INSERT INTO purchase_requests VALUES(?,?,?,?,?,?)", (f"r{i}", hh, member, now - age * DAY, lvl, "approved"))
    t = c.get("/api/f/transparency", headers=DEV).json()
    assert t["approvals"] == {"by_level": {"auto": 1, "notify": 2, "confirm": 0, "family": 1, "block": 1}, "total": 5}
    line = [p for p in t["plain"] if p.startswith("Purchases checked before paying")][0]
    assert line == ("Purchases checked before paying: 5 — 1 approved quietly, 2 approved with a note, 0 confirmed by the person, "
                    "1 sent to the family, 1 stopped.")
    assert "does not keep your messages" in t["plain"][-1] and "never a card number" in t["plain"][-1]
    # the retention table is kept: 13 months of purchase records, used approval tokens for a day
    store.x("CREATE TABLE purchase_tokens (token_hash TEXT PRIMARY KEY, request_id TEXT, used_ts INTEGER)")
    store.x("INSERT INTO purchase_tokens VALUES('a','r0',?)", (now - 2 * DAY,))
    store.x("INSERT INTO purchase_tokens VALUES('b','r1',?)", (now - 3600,))
    store.x("INSERT INTO purchase_tokens VALUES('c','r2',NULL)")
    store.x("INSERT INTO purchase_requests VALUES('old','home','moms-phone',?,'auto','approved')", (now - 400 * DAY,))
    people.purge(store)
    assert {r["token_hash"] for r in store.q("SELECT token_hash FROM purchase_tokens")} == {"b", "c"}
    assert not store.q("SELECT 1 FROM purchase_requests WHERE id='old'") and store.q("SELECT 1 FROM purchase_requests WHERE id='r5'")


def test_approvals_by_level_and_retention_on_the_real_purchases_table(tmp_path):
    purchases = pytest.importorskip("guardian.guardian_features.purchases")
    c, admin, store, sent, deps, _ = _build(tmp_path, assurance, people)
    store.ensure(purchases.SCHEMA)
    now = int(time.time())
    cols = ("id,household,member,actor_kind,merchant_key,category,amount,currency,channel,level,decision,created,"
            "synthetic,canary")
    rows = [("a", "home", "moms-phone", "human", "shop.example", "groceries", 5, "USD", "web", "notify", "approved", now - DAY, 0, 0),
            ("b", "home", "moms-phone", "agent", "shop.example", "gift_cards", 50, "USD", "agent", "block", "declined", now - DAY, 0, 0),
            ("c", "home", "canary:ab", "human", "x.guardian.invalid", "other", 4, "USD", "web", "notify", "approved", now, 1, 1),
            ("d", "home", "moms-phone", "card", "cafe", "dining", 9, "USD", "card", "auto", "approved", now, 1, 0),   # Try a tap
            ("e", "home", "moms-phone", "human", "old.example", "other", 9, "USD", "web", "auto", "approved", now - 400 * DAY, 0, 0)]
    for r in rows:
        store.x(f"INSERT INTO purchase_requests({cols}) VALUES({','.join('?' * 14)})", r)
    t = c.get("/api/f/transparency", headers=DEV).json()
    assert t["approvals"]["by_level"] == {"auto": 0, "notify": 1, "confirm": 0, "family": 0, "block": 1}
    people.purge(store)
    assert not store.q("SELECT 1 FROM purchase_requests WHERE id='e'") and store.q("SELECT 1 FROM purchase_requests WHERE id='a'")
