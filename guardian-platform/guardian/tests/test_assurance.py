"""Part 2 (the assurance layer): member coverage per type, the courts, the canary drill, gates + seal, and the _notify
wrapper in api.py. No network; the AI is a stub."""
import asyncio
import sys
import time
from types import SimpleNamespace

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from features_harness import DAD, DEV, KID, build
import pytest

from guardian.guardian_features import accounts, agents, assurance, computers, devices, docs, kids, payment_pause, safeword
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
def _fake_purchases(bind_cart=True, single_use=True, approve=True, agent_floor=True):
    """A stand-in for purchases.py that follows CONTRACT-PART4 (Decision, cart-bound single-use tokens, the agent floor
    read through deps["agent_level"]). The switches break one guarantee each, so the drill can be shown to catch it."""
    import hashlib
    import secrets
    import types
    m = types.ModuleType("fake_purchases")
    m.SCHEMA = """
CREATE TABLE IF NOT EXISTS purchase_requests (id TEXT PRIMARY KEY, household TEXT, member TEXT, ts INTEGER, level TEXT,
    decision TEXT, amount REAL, merchant TEXT, domain TEXT, cart_hash TEXT, actor_kind TEXT, actor_id TEXT);
CREATE TABLE IF NOT EXISTS purchase_tokens (token_hash TEXT PRIMARY KEY, request_id TEXT, used_ts INTEGER);
CREATE TABLE IF NOT EXISTS purchase_policies (member TEXT PRIMARY KEY, json TEXT);
"""
    rank = {"auto": 0, "notify": 1, "confirm": 2, "family": 3, "block": 4}

    async def evaluate(store, deps, req):
        actor, merchant = req["actor"], req["merchant"]
        cat = next((i.get("category") for i in req.get("items") or [] if i.get("category")), "shopping")
        level = "notify"
        if actor["kind"] == "agent" and agent_floor:
            fl = deps["agent_level"](actor["id"], amount=req["amount"], category=cat, merchant=merchant["domain"], merchant_new=True)
            level = max(level, fl["level"], key=rank.get)
        ok = approve and rank[level] <= 1
        rid = "pr_" + secrets.token_hex(4)
        token = None
        if ok:
            token = "ga_" + secrets.token_hex(8) + "." + rid
            store.x("INSERT INTO purchase_tokens(token_hash,request_id) VALUES(?,?)", (hashlib.sha256(token.encode()).hexdigest(), rid))
        store.x("INSERT INTO purchase_requests VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (rid, deps["household_of"](req["member"]), req["member"], int(time.time()), level,
                 "approved" if ok else ("declined" if level == "block" else "pending"), req["amount"], merchant["name"],
                 merchant["domain"], req.get("cart_hash"), actor["kind"], actor["id"]))
        await deps["notify"](req["member"], "purchase", f"{merchant['name']}: {level}", escalate=level == "family")
        return {"request_id": rid, "level": level, "decision": "approved" if ok else "pending", "reasons": [],
                "approval_token": token}

    def verify(store, body):
        h = hashlib.sha256(str(body["approval_token"]).encode()).hexdigest()
        t = store.q("SELECT * FROM purchase_tokens WHERE token_hash=?", (h,))
        if not t:
            return {"valid": False, "reason": "unknown"}
        if single_use and t[0]["used_ts"]:
            return {"valid": False, "reason": "already used"}
        r = store.q("SELECT * FROM purchase_requests WHERE id=?", (t[0]["request_id"],))[0]
        if bind_cart and body.get("cart_hash") != r["cart_hash"]:
            return {"valid": False, "reason": "the cart changed"}
        if bind_cart and abs(float(body["amount"]) - r["amount"]) > 0.001:
            return {"valid": False, "reason": "the amount changed"}
        if body.get("consume"):
            store.x("UPDATE purchase_tokens SET used_ts=? WHERE token_hash=?", (int(time.time()), h))
        return {"valid": True, "reason": "ok"}
    m.evaluate, m.verify = evaluate, verify
    return m


def _with_money(monkeypatch, purchases=None, agents_present=True):
    """Make assurance see (or not see) the Guardian 2 modules."""
    real = {"agents": agents if agents_present else None, "purchases": purchases, "budget": None}
    monkeypatch.setattr(assurance, "_feature", lambda name: real.get(name))


def _no_canary_left(store):
    for t in ("purchase_requests", "purchase_tokens", "agents", "agent_requests", "agent_spend"):
        if t in assurance._tables(store):
            assert store.q(f"SELECT COUNT(*) n FROM {t}")[0]["n"] == 0, t


def test_drill_plants_eight_scores_purges_and_never_pushes(tmp_path, monkeypatch):
    _with_money(monkeypatch, _fake_purchases())
    c, admin, store, sent, deps, _ = build(tmp_path, *MODS)
    assert c.post("/api/f/assurance/drill", headers=DEV).status_code == 401                             # admin only
    r = admin.post("/api/f/assurance/drill").json()
    assert r["planted"] == 8 and r["found"] == 8 and r["cured"] == 0 and r["mint_error"] == 0 and r["not_available"] == 0
    assert r["pass"] is True and r["detail"] == {p: "found" for p in assurance.PLANTS}, r["detail"]
    assert set(assurance.PLANTS) >= {"approval_replay", "agent_gift_card"}
    assert sent == [] and r["sink"] >= 3                       # the engine's purchase notices went to the sink, not a person
    custody = store.q("SELECT plant, expected, found, cured FROM drill_custody ORDER BY id")
    assert [(x["plant"], x["expected"]) for x in custody] == [(p, e) for p, (e, _, _) in assurance.PLANTS.items()]
    assert all(x["found"] == 1 and x["cured"] == 0 for x in custody)
    # every synthetic row is gone (Guardian 2 tables included); the household pause was never armed
    assert store.q("SELECT COUNT(*) n FROM checks")[0]["n"] == 0
    assert store.q("SELECT COUNT(*) n FROM computer_events")[0]["n"] == 0 and store.q("SELECT COUNT(*) n FROM computers")[0]["n"] == 0
    _no_canary_left(store)
    assert payment_pause.armed_until(store, "home") is None and c.get("/api/f/computers", headers=DEV).json()["computers"] == []
    run = assurance.last_drill(store)
    assert run["pass"] is True and run["planted"] == 8 and run["found"] == 8 and run["not_available"] == 0


def test_drill_money_plants_are_not_available_without_guardian_2(tmp_path, monkeypatch):
    _with_money(monkeypatch, purchases=None)
    store = Store(tmp_path / "na.db")
    r = asyncio.run(assurance.run_drill(store, {"notify": None}))
    assert r["planted"] == 8 and r["found"] == 6 and r["not_available"] == 2 and r["mint_error"] == 0 and r["pass"] is True
    assert r["detail"]["approval_replay"].startswith("not available: purchases.py")
    assert r["detail"]["agent_gift_card"].startswith("not available: purchases.py")
    na = store.q("SELECT plant, found, result FROM drill_custody WHERE plant IN ('approval_replay','agent_gift_card')")
    assert len(na) == 2 and all(x["found"] == 0 and x["result"].startswith("not available") for x in na)
    c3 = assurance._c3_recall(assurance.last_drill(store))
    assert c3["ok"] and c3["why"] == "The last drill found all 6 planted scams (2 not available on this Guardian)."
    # purchases present but agents.py missing: only the agent plant is unavailable
    _with_money(monkeypatch, _fake_purchases(), agents_present=False)
    r = asyncio.run(assurance.run_drill(store, {"notify": None}))
    assert r["found"] == 7 and r["not_available"] == 1
    assert r["detail"]["agent_gift_card"] == "not available: agents.py is not installed on this Guardian"


def test_drill_catches_a_broken_approval_engine(tmp_path, monkeypatch):
    store = Store(tmp_path / "broken.db")
    money = {k: v for k, v in assurance.PLANTS.items() if k in ("approval_replay", "agent_gift_card")}
    # a token that is not bound to its cart, a token that works twice, an engine that lets an agent buy gift cards
    for broken, missed in ((_fake_purchases(bind_cart=False), ["approval_replay"]),
                           (_fake_purchases(single_use=False), ["approval_replay"]),
                           (_fake_purchases(agent_floor=False), ["agent_gift_card"])):
        _with_money(monkeypatch, broken)
        r = asyncio.run(assurance.run_drill(store, {}, plants=money))
        assert r["missed"] == missed and r["pass"] is False, r
        _no_canary_left(store)
    first = store.q("SELECT result FROM drill_custody WHERE plant='approval_replay' ORDER BY id LIMIT 1")[0]["result"]
    assert "swapped cart=ACCEPTED" in first
    c3 = assurance._c3_recall(assurance.last_drill(store))
    assert not c3["ok"] and "an AI assistant buying a gift card" in c3["why"]
    # an engine that approves nothing leaves no token to replay: a named mint error, not a pass
    _with_money(monkeypatch, _fake_purchases(approve=False))
    r = asyncio.run(assurance.run_drill(store, {}, plants={"approval_replay": money["approval_replay"]}))
    assert r["mint_error"] == 1 and "no token to replay" in r["detail"]["approval_replay"] and r["pass"] is False


def test_drill_money_plants_against_the_real_purchases_module(tmp_path):
    pytest.importorskip("guardian.guardian_features.purchases")
    c, admin, store, sent, deps, _ = build(tmp_path, *MODS)
    money = {k: v for k, v in assurance.PLANTS.items() if k in ("approval_replay", "agent_gift_card")}
    r = asyncio.run(assurance.run_drill(store, deps, plants=money))
    assert r["found"] == 2 and r["pass"] is True, r["detail"]
    assert sent == []
    _no_canary_left(store)
    # C5 reads the real table: an old pending family request counts, a canary one never does
    now = int(time.time())
    cols = "id,household,member,actor_kind,merchant_key,category,amount,currency,channel,level,decision,created,canary"
    ins = f"INSERT INTO purchase_requests({cols}) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)"
    store.x(ins, ("w1", "home", "moms-phone", "human", "shop", "other", 600, "USD", "web", "family", "pending", now - 25 * 3600, 1))
    assert assurance.family_waiting(store, "home", now) == 0
    store.x(ins, ("w2", "home", "moms-phone", "human", "shop", "other", 600, "USD", "web", "family", "pending", now - 25 * 3600, 0))
    assert assurance.family_waiting(store, "home", now) == 1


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
def test_gates_fail_honestly_then_certify_when_everything_is_set_up(tmp_path, monkeypatch):
    _with_money(monkeypatch, None, agents_present=False)                  # the original six; Guardian 2 is tested below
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


# ---------------- Guardian 2 (Part 4): the money layer and the family-approval gate ----------------
def test_money_layer_counts_an_approval_policy_and_a_budget_once_guardian_2_is_installed(tmp_path, monkeypatch):
    _with_money(monkeypatch, None, agents_present=False)
    c, admin, store, sent, deps, _ = build(tmp_path, *MODS)
    _fully_set_up(c, admin, store, deps, tmp_path)
    c.post("/api/f/kids/profile", json={"child": True, "label": "Ellie"}, headers=KID)
    m = {x["device"]: x for x in assurance.members(store, deps, "home")}
    assert m["moms-phone"]["coverage"] == 100 and "money" not in m["kids-phone"]["applicable"]     # not installed: as before
    # Guardian 2 installed (its tables exist), nothing set up yet
    store.x("CREATE TABLE purchase_policies (member TEXT PRIMARY KEY, json TEXT)")
    store.x("CREATE TABLE budget_envelopes (id INTEGER PRIMARY KEY, household TEXT, member TEXT, category TEXT, monthly_limit REAL)")
    m = {x["device"]: x for x in assurance.members(store, deps, "home")}
    assert "money" in m["moms-phone"]["missing"] and m["moms-phone"]["coverage"] < 100
    assert "No purchase approval limits are set for Mom's phone — set them under Guardian app → Money → Approvals." in m["moms-phone"]["gaps"]
    kid = m["kids-phone"]
    assert "money" in kid["applicable"] and "money" in kid["missing"]                              # children get the layer now
    assert kid["applicable"] == [l for l in LAYERS if l in APPLIES["child"] or l == "money"]
    assert not any("safe word" in g or "Before I pay" in g for g in kid["gaps"])                  # the pause is not a child's job
    # a policy for Mom -> the next step is her budget; a household-wide envelope covers everyone's budget
    store.x("INSERT INTO purchase_policies VALUES(?,?)", ("moms-phone", '{"auto_under": 25}'))
    gaps = [x for x in assurance.members(store, deps, "home") if x["device"] == "moms-phone"][0]["gaps"]
    assert gaps == ["Mom's phone has no budget yet — add one under Guardian app → Money → Budget (or tap 'Suggest my budget')."]
    store.x("INSERT INTO budget_envelopes(household,member,category,monthly_limit) VALUES('home',NULL,'groceries',400)")
    m = {x["device"]: x for x in assurance.members(store, deps, "home")}
    assert m["moms-phone"]["coverage"] == 100 and "money" in m["moms-phone"]["covered"]
    assert "money" in m["kids-phone"]["missing"]                                                   # still no policy for Ellie
    store.x("INSERT INTO purchase_policies VALUES(?,?)", ("kids-phone", '{"auto_under": 0}'))
    assert "money" in [x for x in assurance.members(store, deps, "home") if x["device"] == "kids-phone"][0]["covered"]
    # a teen: same rule; a caregiver and a guest never get the money layer
    admin.post("/api/f/members/kids-phone/profile", json={"type": "teen"})
    admin.post("/api/f/members/dads-phone/profile", json={"type": "caregiver"})
    m = {x["device"]: x for x in assurance.members(store, deps, "home")}
    assert "money" in m["kids-phone"]["covered"] and "money" not in m["dads-phone"]["applicable"]
    # canary rows never count as somebody's policy
    store.x("INSERT INTO purchase_policies VALUES(?,?)", ("canary:abcd", "{}"))
    assert all(not x["device"].startswith("canary:") for x in assurance.members(store, deps, "home"))


def test_c5_fails_when_a_family_approval_has_waited_more_than_a_day(tmp_path):
    store = Store(tmp_path / "c5.db")
    assurance._ensure(store)
    store.ensure("CREATE TABLE IF NOT EXISTS scan_queue (id INTEGER PRIMARY KEY, ts INTEGER, status TEXT);")
    now = int(time.time())
    drill = {"ts": now - 3600}
    deps = {"lan_watch": SimpleNamespace(_tasks=[object()])}
    c5 = assurance._c5_workers(store, deps, drill, now, "home")
    assert c5["ok"] and c5["detail"]["family_waiting_24h"] == 0                                    # purchases.py not installed
    store.x("CREATE TABLE purchase_requests (id TEXT PRIMARY KEY, household TEXT, member TEXT, ts INTEGER, level TEXT, decision TEXT)")
    rows = [("r1", "home", "moms-phone", now - 2 * 3600, "family", "pending"),      # recent: fine
            ("r2", "home", "moms-phone", now - 30 * 3600, "family", "approved"),    # decided: fine
            ("r3", "home", "moms-phone", now - 30 * 3600, "confirm", "pending"),    # L2, not a family approval
            ("r4", "home", "canary:ab12", now - 30 * 3600, "family", "pending"),    # a drill row never counts
            ("r5", "other", "x-phone", now - 30 * 3600, "family", "pending")]       # another household
    for r in rows:
        store.x("INSERT INTO purchase_requests VALUES(?,?,?,?,?,?)", r)
    assert assurance._c5_workers(store, deps, drill, now, "home")["ok"]
    store.x("INSERT INTO purchase_requests VALUES(?,?,?,?,?,?)", ("r6", "home", "moms-phone", now - 25 * 3600, "family", "pending"))
    c5 = assurance._c5_workers(store, deps, drill, now, "home")
    assert not c5["ok"] and c5["detail"]["family_waiting_24h"] == 1
    assert c5["why"] == "A family approval has been waiting for more than a day."
    assert "Money → Approvals" in c5["fix"] and "restart Security Center" in c5["fix"]
    store.x("INSERT INTO purchase_requests VALUES(?,?,?,?,?,?)", ("r7", "home", "dads-phone", now - 40 * 3600, "family", "pending"))
    assert assurance._c5_workers(store, deps, drill, now, "home")["why"].startswith("2 family approvals have been waiting")


def test_money_layer_reads_the_real_budget_envelope_table(tmp_path):
    budget = pytest.importorskip("guardian.guardian_features.budget")
    store = Store(tmp_path / "b.db")
    store.ensure(budget.SCHEMA)
    store.x("CREATE TABLE purchase_policies (member TEXT PRIMARY KEY, json TEXT)")
    assert assurance._envelope_table(store) == "budget_envelopes"
    ins = "INSERT INTO budget_envelopes(scope,household,category,limit_amt,updated) VALUES(?,?,?,?,?)"
    store.x(ins, ("moms-phone", "home", "groceries", 300, 1))
    ap = assurance._approval_facts(store, "home")
    assert ap["envelope"] == {"moms-phone"} and ap["envelope_all"] is False
    store.x(ins, ("household:home", "home", "dining", 100, 1))
    assert assurance._approval_facts(store, "home")["envelope_all"] is True


def test_network_layer_counts_dns_seen_from_the_phones_own_address(tmp_path):
    """The phone never sends habit reports; its network layer is measured from DNS Guardian answered from the address it
    used (home Wi-Fi) or its tunnel address (away)."""
    from guardian.guardian_addons.integrate import DEVICE_IPS_SCHEMA
    c, admin, store, sent, deps, _ = build(tmp_path, *MODS, extra_deps={"roles_of": lambda h: {"moms-phone": "owner"}})
    store.touch_device("moms-phone", label="Mom")
    def network_covered():
        m = {x["device"]: x for x in c.get("/api/f/members", headers=DEV).json()["members"]}
        return "network" in m["moms-phone"]["covered"]
    assert not network_covered()
    now = int(time.time())
    store.ensure(DEVICE_IPS_SCHEMA)
    store.x("INSERT INTO device_ips(device, ip, ts) VALUES('moms-phone', '192.168.1.33', ?)", (now,))
    assert not network_covered()                                   # an address alone is not filtering
    store.ensure(devices.SCHEMA)
    store.x("INSERT INTO lan_devices(ip, first_seen, last_seen, baseline_until) VALUES('192.168.1.33', ?, ?, ?)", (now, now, now + 86400))
    assert network_covered()                                       # Guardian answered lookups from that address this week
    store.x("UPDATE lan_devices SET last_seen=? WHERE ip='192.168.1.33'", (now - 30 * 86400,))
    assert not network_covered()                                   # but not a month ago


def test_drill_canary_is_insulated_from_the_households_risk_posture():
    """A real alert (say a SIM change) raises posture for the household; the drill's canary shopper must not inherit it."""
    raised = {"risk": "elevated", "why": ["a SIM change"], "min_level": "confirm"}
    mdeps = assurance._money_deps({"advisor_posture": lambda m: raised, "household_of": lambda d: "home"})
    assert mdeps["advisor_posture"](assurance.CANARY_PREFIX + "x")["min_level"] is None
    assert mdeps["advisor_posture"]("moms-phone") == raised            # everyone else keeps the real posture
