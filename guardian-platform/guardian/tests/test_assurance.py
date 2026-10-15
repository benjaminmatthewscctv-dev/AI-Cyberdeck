"""Part 2 (the LUCY part): member coverage per type, the courts, the canary drill, gates + seal, and the _notify
wrapper in api.py. No network; the AI is a stub."""
import asyncio
import sys
import time
from types import SimpleNamespace

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from features_harness import DAD, DEV, KID, build
from guardian.guardian_features import accounts, assurance, computers, devices, docs, kids, payment_pause, safeword
from guardian.guardian_features.assurance import CONDITIONAL, REFUTED, VERIFIED, APPLIES, LAYERS, escalate_through_court, judge
from guardian.guardian_features.store import Store

MODS = (docs, computers, accounts, kids, devices, assurance)
DAY = 86400
SOFT_CLAIM = "A payment was paused because it had the signs of a scam. Please give them a call."


class FakeAI:
    """The court's reader: answers with a fixed score, slowly, with an error, or not at all."""
    configured = True

    def __init__(self, score=None, online=True, delay=0.0, category="upheld", boom=False):
        self.score, self.online, self.delay, self.category, self.boom = score, online, delay, category, boom
        self.calls, self.last = 0, None

    def available(self):
        return self.online

    async def judge(self, task, content, max_chars=6000):
        self.calls += 1
        self.last = (task, content)
        if self.boom:
            raise RuntimeError("reader fell over")
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.score is None:
            return None
        return {"score": self.score, "category": self.category, "reasons": ["an ordinary explanation"], "advice": ""}


def _ts_row(store, device, now):
    store.x("INSERT OR REPLACE INTO habit_counts(device,kind,hour_ts,n) VALUES(?,?,?,?)", (device, "activity", now - now % 3600, 3))


def _fully_set_up(c, admin, store, deps, tmp_path):
    """Every layer covered for Mom (elder, owner) and Dad (adult, verifier); every surface reporting; backup fresh."""
    now = int(time.time())
    store.touch_device("moms-phone", label="Mom")
    store.touch_device("dads-phone", label="Dad")
    for d, h in (("moms-phone", DEV), ("dads-phone", DAD)):
        _ts_row(store, d, now)
        c.post("/api/f/members/flags", json={"flags": {"calls_on": True, "messages_on": True, "extension_on": d == "moms-phone"}}, headers=h)
        store.log_check(d, "payment_pause", {"score": 10, "level": "go", "category": "payment_card"})
        for item in ("port_out_pin", "authenticator", "carrier_account_pin", "email_recovery"):
            c.post("/api/f/account/checklist", json={"id": item, "done": True}, headers=h)
        store.x("INSERT OR IGNORE INTO breach_watch(email,device) VALUES(?,?)", (f"{d}@example.com", d))
    c.post("/api/f/computers/event", json={"machine": "DEN-PC", "kind": "ended"}, headers=DEV)       # sentinel linked, reported now
    safeword.set_word(store, "home", "purple tractor")
    c.post("/api/f/payees", json={"name": "Huntsville Utilities"}, headers=DEV)
    store.x("INSERT INTO lan_devices(ip,first_seen,last_seen,baseline_until) VALUES(?,?,?,?)", ("192.168.1.23", now - 10 * DAY, now, now - 3 * DAY))
    (tmp_path / "backups").mkdir(exist_ok=True)
    (tmp_path / "backups" / "guardian-20261015.db").write_bytes(b"x")
    deps.update({"roles_of": lambda h: {"moms-phone": "owner", "dads-phone": "verifier"}, "dns_status": lambda: {"bound": 2},
                 "lan_watch": SimpleNamespace(_tasks=[object()]), "settings": SimpleNamespace(data_dir=tmp_path)})


# ---------------- 1. profiles + coverage ----------------
def test_layers_apply_by_type_per_the_contract():
    assert set(APPLIES) == {"elder", "adult", "teen", "child", "caregiver", "guest"}
    assert APPLIES["elder"] == tuple(l for l in LAYERS if l != "child_mode")                     # an elder needs all
    assert set(APPLIES["child"]) == {"network", "phone", "messages", "people", "devices", "child_mode"}
    assert APPLIES["guest"] == ("network", "devices")
    assert "child_mode" not in APPLIES["adult"] and "calls" in APPLIES["caregiver"]


def test_default_types_profiles_flags_and_gaps(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, *MODS, extra_deps={"roles_of": lambda h: {"moms-phone": "owner", "dads-phone": "verifier"}})
    store.touch_device("moms-phone", label="Mom")
    store.touch_device("dads-phone", label="Dad")
    c.post("/api/f/kids/profile", json={"child": True, "label": "Ellie"}, headers=KID)
    m = {x["device"]: x for x in c.get("/api/f/members", headers=DEV).json()["members"]}
    assert m["moms-phone"]["type"] == "elder" and m["dads-phone"]["type"] == "adult" and m["kids-phone"]["type"] == "child"
    assert m["kids-phone"]["label"] == "Ellie" and m["kids-phone"]["coverage"] < 100
    assert m["kids-phone"]["applicable"] == list(APPLIES["child"]) and "child_mode" in m["kids-phone"]["covered"]   # kids profile = child mode
    # every gap is one plain next action that names the screen
    gaps = "\n".join(m["moms-phone"]["gaps"])
    assert "Settings → Calls" in gaps and "Safe word" in gaps and "Known payees" in gaps and "Mom's phone" in gaps
    assert not any("verifier" in g for g in m["moms-phone"]["gaps"])                                  # Dad is a verifier
    # the phone reports what is switched on; stale or absent flags do not count
    r = c.post("/api/f/members/flags", json={"flags": {"calls_on": True, "messages_on": 1, "bogus": True}}, headers=KID).json()
    assert r == {"ok": True, "flags": {"calls_on": True, "messages_on": True}}
    k = [x for x in c.get("/api/f/members", headers=KID).json()["members"] if x["device"] == "kids-phone"][0]
    assert "messages" in k["covered"] and "phone" in k["covered"]
    assert c.post("/api/f/members/flags", json={"flags": {"calls_on": True}}).status_code == 401
    # set a type explicitly (device or admin), label flows to device_meta; a guest is a LAN client
    r = admin.post("/api/f/members/moms-phone/profile", json={"type": "caregiver", "label": "Aunt May"}).json()
    assert r["type"] == "caregiver" and r["layers"] == list(APPLIES["caregiver"])
    assert c.post("/api/f/members/dads-phone/profile", json={"type": "wizard"}, headers=DEV).status_code == 400
    c.post("/api/f/members/lan:192.168.1.23/profile", json={"type": "guest", "label": "Living room TV"}, headers=DEV)
    m = {x["device"]: x for x in admin.get("/api/f/members").json()["members"]}
    assert m["moms-phone"]["type"] == "caregiver" and m["moms-phone"]["label"] == "Aunt May" and m["moms-phone"]["set"]
    assert store.q("SELECT label FROM device_meta WHERE device='moms-phone'")[0]["label"] == "Aunt May"
    g = m["lan:192.168.1.23"]
    assert g["type"] == "guest" and g["applicable"] == ["network", "devices"] and g["coverage"] == 0
    assert "Living room TV has not been seen on the home network" in g["gaps"][0]
    assert c.get("/api/f/members").status_code == 401


def test_people_gap_without_a_verifier_and_full_coverage_when_set_up(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, *MODS)
    store.touch_device("moms-phone", label="Mom")
    m = c.get("/api/f/members", headers=DEV).json()["members"][0]
    assert m["type"] == "elder"                                                                       # first phone = the owner's
    assert "Mom's phone has no verifier yet — send an invite from Circle." in m["gaps"]
    _fully_set_up(c, admin, store, deps, tmp_path)
    cov = assurance.coverage(store, deps, "home")
    assert {x["device"]: x["coverage"] for x in cov["members"]} == {"moms-phone": 100, "dads-phone": 100}
    assert cov["gaps"] == [] and cov["average"] == 100
    # a phone not seen for 3 days: the honest sentence from the contract
    store.x("UPDATE device_meta SET last_seen=? WHERE device='moms-phone'", (int(time.time()) - 3 * DAY,))
    gaps = [x for x in assurance.members(store, deps, "home") if x["device"] == "moms-phone"][0]["gaps"]
    assert gaps == ["Mom's phone has not been seen for 3 days — open the app on it."]


# ---------------- 2. courts ----------------
def test_court_rules_first_hard_evidence_never_asks_the_ai():
    ai = FakeAI(score=0)                                                                               # would refute anything
    assert judge_sync("sim_swap", "Mom's phone SIM changed unexpectedly.", None, ai)["verdict"] == VERIFIED
    v = judge_sync("remote_access", "Stop: a remote-control program (anydesk) started on the computer 'DEN-PC'.", None, ai)
    assert v["verdict"] == VERIFIED and "remote-control" in v["basis"]
    assert judge_sync("remote_access", "Stop: a program started.", {"event": {"kind": "danger"}}, ai)["verdict"] == VERIFIED
    assert judge_sync("check", "Something looks off.", {"text": "pay with an Apple gift card"}, ai)["verdict"] == VERIFIED
    assert judge_sync("check", "Something looks off.", {"known_bad": True}, ai)["verdict"] == VERIFIED
    assert judge_sync("check_fraud", "The check cleared for a different amount.", None, ai)["verdict"] == VERIFIED
    assert ai.calls == 0


def test_court_ai_matrix_refuted_verified_conditional_timeout_error_absent():
    # a refutation needs evidence: with only the claim, a doubting reader can soften but never silence
    assert judge_sync("payment", SOFT_CLAIM, None, FakeAI(score=5))["verdict"] == CONDITIONAL
    EVID = {"message": "Hi Grandma, running late, see you Sunday"}
    assert judge_sync("payment", SOFT_CLAIM, EVID, FakeAI(score=5))["verdict"] == REFUTED
    assert judge_sync("payment", SOFT_CLAIM, EVID, FakeAI(score=70, category="refuted"))["verdict"] == REFUTED
    assert judge_sync("payment", SOFT_CLAIM, None, FakeAI(score=90))["verdict"] == VERIFIED
    assert judge_sync("payment", SOFT_CLAIM, None, FakeAI(score=45))["verdict"] == CONDITIONAL
    assert judge_sync("payment", SOFT_CLAIM, None, FakeAI(online=False))["verdict"] == CONDITIONAL
    assert judge_sync("payment", SOFT_CLAIM, None, None)["verdict"] == CONDITIONAL
    assert judge_sync("payment", SOFT_CLAIM, None, FakeAI(score=None))["verdict"] == CONDITIONAL
    assert judge_sync("payment", SOFT_CLAIM, None, FakeAI(boom=True))["verdict"] == CONDITIONAL
    slow = judge_sync("payment", SOFT_CLAIM, None, FakeAI(score=90, delay=0.3), budget=0.05)
    assert slow["verdict"] == CONDITIONAL and "seconds" in slow["basis"]
    # the court sees the claim and the raw evidence under a court task, never a detector's reasons
    ai = FakeAI(score=50)
    judge_sync("payment", SOFT_CLAIM, {"method": "gift_card", "amount": "1000_4999"}, ai)
    task, content = ai.last
    assert "DISPROVE" in task and content.startswith("CLAIM: " + SOFT_CLAIM) and "gift_card" in content and "reasons" not in content


def test_escalate_through_court_wrapper_and_ledger_conservation(tmp_path):
    store = Store(tmp_path / "c.db")
    sent = []

    async def notify(device, category, message, escalate=False):
        sent.append((device, category, message, escalate))
    refuting = escalate_through_court(notify, store, FakeAI(score=5))
    asyncio.run(refuting("moms-phone", "unusual_activity", "Unusual activity: three unknown calls.", escalate=True,
                         evidence={"calls": ["a saved contact", "a saved contact", "the pharmacy"]}))
    assert sent == []                                                                                  # REFUTED: recorded, not pushed
    asyncio.run(refuting("moms-phone", "weekly_brief", "Your local brief.", escalate=False))          # not serious: untouched
    assert sent == [("moms-phone", "weekly_brief", "Your local brief.", False)]
    rules_only = escalate_through_court(notify, store, None)
    asyncio.run(rules_only("moms-phone", "payment_gift_card", SOFT_CLAIM, escalate=True))
    assert sent[-1] == ("moms-phone", "payment_gift_card", "Possible: " + SOFT_CLAIM, True)             # CONDITIONAL: softer words
    asyncio.run(rules_only("moms-phone", "sim_swap", "Mom's phone SIM changed unexpectedly.", escalate=True))
    assert sent[-1][2] == "Mom's phone SIM changed unexpectedly." and sent[-1][3] is True              # VERIFIED: as is
    led = assurance.ledger(store)
    assert led["counts"] == {VERIFIED: 1, CONDITIONAL: 1, REFUTED: 1} and led["total"] == 3 and led["balanced"]
    assert led["refuted"][0]["claim"].startswith("Unusual activity") and led["refuted"][0]["pushed"] == 0
    assert round(led["refuted_share"], 2) == 0.33
    assert not any("three unknown calls" in r["basis"] for r in led["entries"])                       # basis is the court's, not the detector's

    async def broken(device, category, message, escalate=False):
        raise RuntimeError("push service down")
    asyncio.run(escalate_through_court(broken, store, None)("moms-phone", "recovery", "They started recovery steps.", escalate=True))
    led = assurance.ledger(store)
    assert not led["balanced"] and led["unbalanced"] == 1 and "push failed" in led["entries"][0]["basis"]
    assert assurance._c4_courts(led)["ok"] is False


# ---------------- 3. canary drill ----------------
def test_drill_plants_six_scores_purges_and_never_pushes(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, *MODS)
    assert c.post("/api/f/assurance/drill", headers=DEV).status_code == 401                             # admin only
    r = admin.post("/api/f/assurance/drill").json()
    assert r["planted"] == 6 and r["found"] == 6 and r["cured"] == 0 and r["mint_error"] == 0 and r["pass"] is True
    assert r["detail"] == {p: "found" for p in assurance.PLANTS}
    assert sent == [] and r["sink"] == 0                                                               # nothing synthetic reached a person
    custody = store.q("SELECT plant, expected, found, cured FROM drill_custody ORDER BY id")
    assert [(x["plant"], x["expected"]) for x in custody] == [(p, e) for p, (e, _, _) in assurance.PLANTS.items()]
    assert all(x["found"] == 1 and x["cured"] == 0 for x in custody)
    # every synthetic row is gone; the household pause was never armed
    assert store.q("SELECT COUNT(*) n FROM checks")[0]["n"] == 0
    assert store.q("SELECT COUNT(*) n FROM computer_events")[0]["n"] == 0 and store.q("SELECT COUNT(*) n FROM computers")[0]["n"] == 0
    assert payment_pause.armed_until(store, "home") is None and c.get("/api/f/computers", headers=DEV).json()["computers"] == []
    run = assurance.last_drill(store)
    assert run["pass"] is True and run["planted"] == 6 and run["found"] == 6


def test_drill_retries_once_names_misses_and_counts_mint_errors(tmp_path):
    store = Store(tmp_path / "d.db")
    sent = []

    async def notify(*a, **k):
        sent.append(a)
    calls = {"flaky": 0}

    async def flaky(store, deps, nonce):
        calls["flaky"] += 1
        await deps["notify"]("someone", "canary", "should go to the sink", escalate=True)                 # the sink, not a person
        return {"hit": calls["flaky"] > 1}

    async def never(store, deps, nonce):
        return {"hit": False}

    async def broken(store, deps, nonce):
        raise ValueError("no such pipeline")
    scorer = lambda store, nonce, out, expected: (bool(out.get("hit")), f"hit={out.get('hit')}")        # noqa: E731
    plants = {"flaky": ("x", flaky, scorer), "never": ("x", never, scorer), "broken": ("x", broken, scorer)}
    r = asyncio.run(assurance.run_drill(store, {"notify": notify}, plants=plants))
    assert sent == [] and r["sink"] == 2
    assert r["found"] == 0 and r["cured"] == 1 and r["mint_error"] == 1 and r["missed"] == ["never"] and r["pass"] is False
    assert r["detail"]["flaky"].startswith("cured on retry") and r["detail"]["never"].startswith("missed") and "ValueError" in r["detail"]["broken"]
    assert store.q("SELECT COUNT(*) n FROM drill_custody WHERE plant='flaky' AND cured=1 AND found=1")[0]["n"] == 1
    c3 = assurance._c3_recall(assurance.last_drill(store))
    assert c3["ok"] is False and "never" in c3["why"] and c3["fix"]


# ---------------- 4. gates, card, seal ----------------
def test_gates_fail_honestly_then_certify_when_everything_is_set_up(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, *MODS)
    assert c.get("/api/f/assurance/card").status_code == 401
    card = c.get("/api/f/assurance/card", headers=DEV).json()
    assert card["verdict"] == "PROCESS-COMPLETE" and card["headline"].startswith("Not fully protected: ")
    names = {f["check"] for f in card["failing"]}
    assert {"C1 SURFACES", "C2 COVERAGE", "C3 RECALL", "C5 WORKERS"} <= names
    assert all(f["why"] and f["fix"] for f in card["failing"])
    assert [x["check"] for x in card["checks"]] == ["C1", "C2", "C3", "C4", "C5", "C6"]
    assert card["checks"][5]["ok"] and "skipped" in card["checks"][5]["why"]                          # no backup folder configured
    assert store.q("SELECT COUNT(*) n FROM receipts")[0]["n"] == 6
    _fully_set_up(c, admin, store, deps, tmp_path)
    admin.post("/api/f/assurance/drill")
    card = admin.get("/api/f/assurance/card").json()
    assert card["verdict"] == "CERTIFIED" and card["failing"] == [], card["failing"]
    assert card["headline"].startswith("Protected — checked 6 ways at ") and card["seal"][:4] in card["headline"]
    assert len(card["seal"]) == 16 and int(card["seal"], 16) >= 0
    f = card["fields"]
    assert f["members"] == 2 and f["coverage_lowest"] == 100 and f["drill_found"] == 6 and f["dns"] == 2 and f["verifiers"] == 1
    assert f["checks"] == {k: True for k in ("C1", "C2", "C3", "C4", "C5", "C6")}
    # a stale phone fails C1 with the honest sentence; the backup age fails C6
    store.x("UPDATE device_meta SET last_seen=? WHERE device='dads-phone'", (int(time.time()) - 3 * DAY,))
    card = admin.get("/api/f/assurance/card").json()
    assert card["verdict"] == "PROCESS-COMPLETE" and "Dad's phone has not been seen for 3 days" in card["failing"][0]["why"]
    assert card["failing"][0]["fix"] == "Open the Guardian app on it."
    import os
    old = time.time() - 40 * 3600
    os.utime(tmp_path / "backups" / "guardian-20261015.db", (old, old))
    assert any(x["check"] == "C6 BACKUP" and "hours old" in x["why"] for x in admin.get("/api/f/assurance/card").json()["failing"])
    # the dashboard contribution
    s = assurance.summary(store, "home")
    assert set(s) >= {"verdict", "seal", "headline", "checks", "coverage", "drill", "court"} and len(s["coverage"]["members"]) == 2


def test_seal_is_reproducible_and_tamper_evident(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, *MODS)
    a = assurance.card(store, deps, "home", now=1_800_000_000, write_receipts=False)
    b = assurance.card(store, deps, "home", now=1_800_000_000, write_receipts=False)
    assert a["seal"] == b["seal"] == assurance.seal_of(a["fields"], a["verdict"])
    assert assurance.card(store, deps, "home", now=1_800_000_001, write_receipts=False)["seal"] != a["seal"]
    assert c.post("/api/f/assurance/verify", json={"card": a}, headers=DEV).json()["valid"] is True
    assert admin.post("/api/f/assurance/verify", json=a).json()["valid"] is True                       # the bare card works too
    forged = {**a, "verdict": "CERTIFIED"}
    r = c.post("/api/f/assurance/verify", json={"card": forged}, headers=DEV).json()
    assert r["valid"] is False and "changed" in r["message"]
    forged = {**a, "fields": {**a["fields"], "members": 99}}
    assert c.post("/api/f/assurance/verify", json={"card": forged}, headers=DEV).json()["valid"] is False
    assert c.post("/api/f/assurance/verify", json={"card": "nope"}, headers=DEV).status_code == 400
    assert c.post("/api/f/assurance/verify", json={"card": a}).status_code == 401
    assert c.get("/api/f/assurance/court", headers=DEV).status_code == 401 and admin.get("/api/f/assurance/court").json()["total"] == 0


def test_worker_schedule_and_start_stop(tmp_path):
    import datetime as dt
    at_3 = dt.datetime(2026, 10, 15, 3, 0).timestamp()
    assert assurance.seconds_until(4, at_3) == 3600
    assert assurance.seconds_until(4, at_3 + 2 * 3600) == 23 * 3600                                      # 05:00 -> tomorrow 04:00
    c, admin, store, sent, deps, results = build(tmp_path, *MODS)
    w = results[-1]
    assert isinstance(w, assurance.AssuranceWorker) and hasattr(w, "start") and hasattr(w, "stop")

    async def go():
        w.start()
        w.start()
        assert len(w._tasks) == 2
        await asyncio.sleep(0)
        await w.stop()
        assert w._tasks == []
    asyncio.run(go())


# ---------------- 5. the _notify wrapper in api.py ----------------
def _wired(tmp_path):
    from guardian.guardian_features.ai import AINode
    from guardian.guardian_features.api import mount_features
    app, sent = FastAPI(), []

    def require_auth(x_admin: str = Header(default="")):
        if x_admin != "yes":
            raise HTTPException(401)

    def device_auth(authorization: str = Header(default="")):
        if not authorization.startswith("Bearer "):
            raise HTTPException(401)
        return authorization[7:]

    async def notify(device, category, message, escalate=False):
        sent.append((device, category, message, escalate))
    f = mount_features(app, require_auth=require_auth, device_auth=device_auth, notify=notify, db_path=tmp_path / "w.db",
                       ai=AINode(url=""))                                                              # rules-only
    return TestClient(app), f, sent


def test_api_notify_goes_through_the_court(tmp_path):
    c, f, sent = _wired(tmp_path)
    assert any(isinstance(w, assurance.AssuranceWorker) for w in f.workers)
    c.post("/api/f/pay/assess", json={"answers": {"protect_money": True}, "method": "gift_card", "amount": "1000_4999"}, headers=DEV)
    assert sent[-1][2].startswith("Possible: A payment was paused") and sent[-1][3] is True            # no AI -> CONDITIONAL
    c.post("/api/f/account/sim", json={"state": "changed", "carrier": "AT&T"}, headers=DEV)
    assert sent[-1][1] == "sim_swap" and not sent[-1][2].startswith("Possible") and sent[-1][3] is True   # hard -> VERIFIED
    led = c.get("/api/f/assurance/court", headers={"x-admin": "yes"}).json()
    assert led["counts"] == {VERIFIED: 1, CONDITIONAL: 1, REFUTED: 0} and led["balanced"]
    fam = c.get("/api/f/family", headers={"x-admin": "yes"}).json()
    assert fam["assurance"]["verdict"] == "PROCESS-COMPLETE" and fam["assurance"]["seal"]


def test_api_notify_is_unchanged_without_the_assurance_module(tmp_path, monkeypatch):
    import guardian.guardian_features as pkg
    monkeypatch.setitem(sys.modules, "guardian.guardian_features.assurance", None)                    # import -> ImportError
    monkeypatch.delattr(pkg, "assurance", raising=False)
    c, f, sent = _wired(tmp_path)
    assert not any(type(w).__name__ == "AssuranceWorker" for w in f.workers)
    c.post("/api/f/pay/assess", json={"answers": {"protect_money": True}, "method": "gift_card", "amount": "1000_4999"}, headers=DEV)
    assert sent[-1][2].startswith("A payment was paused") and sent[-1][3] is True
    assert c.get("/api/f/assurance/card", headers=DEV).status_code == 404


def judge_sync(kind, claim, evidence, ai, **kw):
    return asyncio.run(judge(kind, claim, evidence, ai, **kw))
