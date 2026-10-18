"""Guardian 2 (Part 4): the approval engine — five levels, cart binding, single-use tokens, decide, notifications."""
import asyncio
import json
import time

import pytest

from features_harness import DAD, DEV, KID, build
from guardian.guardian_features import agents, assurance, budget, computers, payment_pause, people, purchases
from guardian.guardian_features.purchases import cart_hash, evaluate, verify

CG = {"Authorization": "Bearer cg-phone"}
ROLES = {"moms-phone": "owner", "dads-phone": "verifier", "cg-phone": "caregiver"}
KROGER = {"name": "Kroger", "domain": "kroger.com"}


def setup(tmp_path, roles=None, mods=(), **extra):
    r = ROLES if roles is None else roles
    deps_extra = {"roles_of": lambda h: dict(r), **extra}
    c, admin, store, sent, deps, res = build(tmp_path, people, *mods, budget, purchases, extra_deps=deps_extra)
    store.touch_device("moms-phone", label="Mom")
    store.touch_device("dads-phone", label="Sam")
    return c, admin, store, sent, deps


def run(coro):
    return asyncio.run(coro)


def ev(store, deps, **kw):
    req = {"member": "moms-phone", "merchant": KROGER, "amount": 10, "channel": "web"}
    req.update(kw)
    return run(evaluate(store, deps, req))


def profile(store, device, type_, label=None):
    store.ensure(assurance.SCHEMA)
    assurance.set_profile(store, "home", device, type_, label)


def make_known(store, deps, member="moms-phone", merchant=KROGER, n=2):
    for i in range(n):
        d = ev(store, deps, member=member, merchant=merchant, amount=1 + i * 0.37)
        assert d["decision"] == "approved"


# ====================================================================== levels by member type
@pytest.mark.parametrize("mtype,cases", [
    ("elder", [(10, "auto"), (25, "notify"), (99, "notify"), (150, "confirm"), (600, "family")]),
    ("adult", [(50, "auto"), (150, "notify"), (600, "confirm"), (3000, "family")]),
    ("teen", [(10, "auto"), (30, "notify"), (60, "confirm"), (200, "family")]),
    ("child", [(5, "confirm"), (15, "confirm"), (30, "family")]),
    ("caregiver", [(10, "auto"), (50, "notify"), (80, "confirm"), (300, "family")]),
])
def test_levels_by_member_type(tmp_path, mtype, cases):
    c, admin, store, sent, deps = setup(tmp_path)
    profile(store, "moms-phone", mtype)
    make_known(store, deps) if mtype != "child" else None
    if mtype == "child":                        # a child's purchases are never silent: seed history directly
        for i in range(2):
            store.x("INSERT INTO purchase_requests(id,household,member,actor_kind,merchant_key,category,amount,currency,"
                    "channel,level,decision,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (f"pr_seed{i}", "home", "moms-phone", "human", "kroger.com", "groceries", 1, "USD", "web", "confirm",
                     "approved", int(time.time())))
    for amount, level in cases:
        d = ev(store, deps, amount=amount)
        assert d["level"] == level, (mtype, amount, d["reasons"])
        assert d["decision"] == purchases.DECISION_OF[level]
        assert ("approval_token" in d) == (d["decision"] == "approved")
        assert d["reasons"] and all(isinstance(x, str) and x for x in d["reasons"]) and d["advice"]


def test_unknown_phone_gets_elder_thresholds_and_guest_is_blocked(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path, roles={})
    assert budget.member_type(store, "someone-new") == "elder"
    d = ev(store, deps, member="someone-new", amount=150)
    assert d["level"] == "confirm"
    g = ev(store, deps, member="lan:192.168.1.50", amount=5)
    assert g["level"] == "block" and g["decision"] == "declined" and "visitor" in g["reasons"][0]
    # the circle role is used when there is no profile: a verifier is an adult
    c, admin, store, sent, deps = setup(tmp_path / "b")
    assert budget.member_type(store, "dads-phone", deps) == "adult" and budget.member_type(store, "cg-phone", deps) == "caregiver"
    store.x("CREATE TABLE IF NOT EXISTS kid_profiles(device TEXT PRIMARY KEY, household TEXT, label TEXT, purchase_limit REAL, ts INTEGER)")
    store.x("INSERT INTO kid_profiles VALUES('kids-phone','home','Ava',20,0)")
    assert budget.member_type(store, "kids-phone", deps) == "child"


def test_new_shop_notifies_then_becomes_known(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    d1 = ev(store, deps, amount=5)
    assert d1["level"] == "notify" and any("haven't used" in r for r in d1["reasons"])
    ev(store, deps, amount=6)
    d3 = ev(store, deps, amount=7)
    assert d3["level"] == "auto" and d3["decision"] == "approved" and d3["advice"] == "Approved. Nothing else to do."
    assert d3["category"] == "groceries"


def test_same_request_twice_returns_the_open_one(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    a = ev(store, deps, amount=150)
    b = ev(store, deps, amount=150)
    assert a["decision"] == "pending" and a["request_id"] == b["request_id"]
    assert len([s for s in sent if s[1] == "purchase_confirm"]) == 1           # no second ping for a page reload


# ====================================================================== budget bumps
def test_budget_bumps_the_level(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    profile(store, "moms-phone", "elder")
    make_known(store, deps)                                 # $1.00 + $1.37 already spent on groceries
    budget.set_envelope(store, "moms-phone", "home", "groceries", 100, False)
    d = ev(store, deps, amount=20)                          # 22.37 / 100
    assert d["level"] == "auto" and d["budget"]["envelope"] == "groceries" and d["budget"]["limit"] == 100
    store.x("INSERT INTO budget_spend(household,member,ts,category,amount,source) VALUES('home','moms-phone',?,'groceries',55,'card')",
            (int(time.time()),))
    d = ev(store, deps, amount=6)                           # 22.37 + 55 + 6 = 83.37 -> 83 % -> notify
    assert d["level"] == "notify" and any("getting close" in r for r in d["reasons"])
    assert "left this month" in d["advice"]
    d = ev(store, deps, amount=21)                          # 83.37 + 21 = 104 % -> confirm (20 again = the same cart)
    assert d["level"] == "confirm" and any("over its $100.00 budget" in r for r in d["reasons"])
    d = ev(store, deps, amount=45)                          # > 120 % for an elder -> family
    assert d["level"] == "family" and any("well over" in r for r in d["reasons"])
    profile(store, "moms-phone", "adult")
    d = ev(store, deps, amount=46)                          # an adult stays at confirm
    assert d["level"] == "confirm"


# ====================================================================== risk signals
def test_gift_cards_crypto_and_transfers_need_the_family(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    make_known(store, deps, merchant={"name": "Target", "domain": "target.com"})
    d = ev(store, deps, merchant={"name": "Target", "domain": "target.com"}, amount=50,
           items=[{"name": "Apple Gift Card", "qty": 1, "price": 50}])
    assert d["category"] == "gift_cards" and d["level"] == "family" and "Gift cards" in d["reasons"][0]
    d = ev(store, deps, merchant={"name": "Coin Kiosk", "mcc": "6051"}, amount=20, channel="in_store")
    assert d["category"] == "crypto" and d["level"] == "family"
    d = ev(store, deps, merchant={"name": "Western Union"}, amount=20)
    assert d["category"] == "money_transfer" and d["level"] == "family"
    # the person's own category pick never hides a risky one
    d = ev(store, deps, merchant={"name": "Corner shop"}, amount=20, category="groceries",
           items=[{"name": "Google Play card", "qty": 1, "price": 20}])
    assert d["category"] == "gift_cards"


def test_payment_pause_and_warnings(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path, mods=(computers,))
    make_known(store, deps)
    payment_pause.arm(store, "home", 24)
    d = ev(store, deps, amount=5)
    assert d["level"] == "family" and any("Payments are paused" in r for r in d["reasons"])
    assert "hang up first" in d["advice"]
    d = ev(store, deps, merchant={"name": "Target", "domain": "target.com"}, amount=25,
           items=[{"name": "Vanilla gift card", "qty": 1, "price": 25}])
    assert d["level"] == "block" and d["decision"] == "declined"
    payment_pause.disarm(store, "home")
    # a remote-control session on a family computer in the last 24 hours (computers.py stores score >= 70)
    store.x("INSERT INTO computer_events(household,device,machine,kind,tool,signed,score,flags,ts) VALUES(?,?,?,?,?,?,?,?,?)",
            ("home", "moms-phone", "DEN-PC", "danger", "AnyDesk", 0, 100, "{}", int(time.time()) - 600))
    d = ev(store, deps, amount=6)
    assert d["level"] == "family" and any("scam warning" in r and "remote-control" in r for r in d["reasons"])


def test_website_check_and_lists(tmp_path):
    calls = []

    def site(url):
        calls.append(url)
        if "bad-shop" in url:
            return {"score": 95, "action": "block", "category": "phishing", "reasons": ["Copies a well-known shop"]}
        if "iffy" in url:
            return {"score": 55, "action": "warn", "category": "new_domain", "reasons": ["Registered 4 days ago"]}
        return {"score": 0, "action": "allow", "category": "", "reasons": []}
    c, admin, store, sent, deps = setup(tmp_path, check_site=site)
    d = ev(store, deps, merchant={"name": "Deals", "domain": "bad-shop.example"}, amount=5)
    assert d["level"] == "block" and "not safe" in d["reasons"][0] and "Copies" in d["reasons"][0]
    assert "card details" in d["advice"]
    d = ev(store, deps, merchant={"name": "Iffy", "domain": "iffy.example"}, amount=5)
    assert d["level"] == "family" and "warning signs" in d["reasons"][0]
    # the card channel never waits for the website check
    n = len(calls)
    d = ev(store, deps, merchant={"name": "Deals", "domain": "bad-shop.example"}, amount=5, channel="card")
    assert len(calls) == n and d["level"] != "block"
    # the family's deny list blocks; an allowed shop skips the website check and counts as known
    purchases.set_policy(store, "moms-phone", {"deny_merchants": ["evil.example"], "allow_merchants": ["iffy.example"]}, "admin")
    d = ev(store, deps, merchant={"name": "Evil", "domain": "www.evil.example"}, amount=5)
    assert d["level"] == "block" and "blocked list" in d["reasons"][0]
    n = len(calls)
    d = ev(store, deps, merchant={"name": "Iffy", "domain": "iffy.example"}, amount=4)
    assert len(calls) == n and d["level"] == "auto"


def test_blocked_category_child_allowance_and_posture(tmp_path):
    worried = set()
    c, admin, store, sent, deps = setup(tmp_path, advisor_posture=lambda m: {"risk": "elevated", "why": "Three scam calls this week"}
                                        if m in worried else {"risk": "normal"})
    profile(store, "kids-phone", "child")
    d = ev(store, deps, member="kids-phone", merchant={"name": "Coinbase", "domain": "coinbase.com"}, amount=5)
    assert d["level"] == "block" and any("switched off" in r for r in d["reasons"])
    store.x("CREATE TABLE IF NOT EXISTS kid_profiles(device TEXT PRIMARY KEY, household TEXT, label TEXT, purchase_limit REAL, ts INTEGER)")
    store.x("INSERT INTO kid_profiles VALUES('teen-phone','home','Max',15,0)")
    profile(store, "teen-phone", "teen")
    d = ev(store, deps, member="teen-phone", merchant={"name": "Steam", "domain": "steampowered.com"}, amount=18)
    assert d["level"] == "family" and any("allowance" in r for r in d["reasons"])
    profile(store, "dads-phone", "adult")
    make_known(store, deps, member="dads-phone")
    worried.add("dads-phone")
    d = ev(store, deps, member="dads-phone", amount=10)
    assert d["level"] == "confirm" and any("Three scam calls" in r for r in d["reasons"])


def test_unusual_hour_and_quiet_hours_raise_one_level(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    make_known(store, deps)
    now = int(time.time())
    hour = ((now - 6 * 3600) // 3600) % 24
    hours = [5.0] * 24
    hours[hour] = 0.0
    store.x("INSERT OR REPLACE INTO habit_baseline(device,kind,state) VALUES(?,?,?)", ("moms-phone", "activity", json.dumps({"hours": hours})))
    store.x("UPDATE device_meta SET first_seen=? WHERE device='moms-phone'", (now - 10 * 86400,))
    d = ev(store, deps, amount=10)
    assert d["level"] == "notify" and any("usually quiet" in r for r in d["reasons"])
    d = ev(store, deps, amount=600)                     # already a family check: stays there, never past L3
    assert d["level"] == "family"
    store.x("DELETE FROM habit_baseline")
    h = time.localtime(now).tm_hour
    purchases.set_policy(store, "moms-phone", {"quiet_hours": [h, (h + 1) % 24]}, "admin")
    d = ev(store, deps, amount=11)
    assert d["level"] == "notify" and any("quiet hours" in r for r in d["reasons"])


# ====================================================================== cart binding
def test_cart_hash_exact_bytes():
    m = {"name": "Kroger", "domain": "www.Kroger.com"}
    items = [{"name": "Milk", "qty": 2, "price": 3.49}, {"name": "Bread", "qty": 1, "price": 2.5}]
    raw = purchases.canonical_cart(m, items, 9.48, "usd")
    assert raw == (b'{"currency":"USD","items":[{"name":"Bread","price":"2.50","qty":1},{"name":"Milk","price":"3.49","qty":2}],'
                   b'"merchant":"kroger.com","total":"9.48"}')
    assert cart_hash(m, items, 9.48, "usd") == "a298d0723692ab9205406c606279ebb6147b2e7a70e4cadd785b617fa421e2ef"
    # order of items, "$" strings and white space do not change it; a different price does
    assert cart_hash(m, list(reversed(items)), "$9.48", " USD ") == cart_hash(m, items, 9.48, "usd")
    assert cart_hash({"name": "x", "domain": " kroger.com "}, [{"name": " Milk ", "qty": "2", "price": "3.49"},
                                                              {"name": "Bread", "qty": 1.2, "price": 2.5}], 9.48, None) == cart_hash(m, items, 9.48, "usd")
    assert cart_hash(m, [{"name": "Milk", "qty": 2, "price": 3.50}, items[1]], 9.48, "usd") != cart_hash(m, items, 9.48, "usd")
    assert purchases.amount_str(1.005) == "1.01" and purchases.amount_str(2) == "2.00" and purchases.amount_str("$1,234.5") == "1234.50"
    assert b'"items":[]' in purchases.canonical_cart({"name": "Café Luna"}, [], 5, "USD")
    assert "café".encode() in purchases.canonical_cart({"name": "Café"}, [], 5, "USD")          # UTF-8, not \\u escapes


def test_server_recomputes_and_refuses_a_mismatch(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    items = [{"name": "Milk", "qty": 2, "price": 3.49}, {"name": "Bread", "qty": 1, "price": 2.5}]
    good = cart_hash(KROGER, items, 9.48, "USD")
    d = ev(store, deps, amount=9.48, items=items, cart_hash=good)
    assert d["decision"] == "approved" and d["cart_hash"] == good
    d2 = ev(store, deps, amount=9.48, items=items)                 # no hash sent: the server's own is bound
    assert d2["cart_hash"] == good
    bad = ev(store, deps, amount=9.48, items=items[:1], cart_hash=good)
    assert bad["level"] == "block" and bad["decision"] == "declined" and "cart" in bad["reasons"][0]
    assert "check it" in bad["advice"]
    # through the route, same answer
    r = c.post("/api/f/purchases/request", json={"merchant": KROGER, "amount": 9.48, "items": items[:1], "cart_hash": good},
               headers=DEV).json()
    assert r["level"] == "block"


# ====================================================================== tokens
def test_token_single_use_binding_and_expiry(tmp_path, monkeypatch):
    c, admin, store, sent, deps = setup(tmp_path)
    items = [{"name": "Milk", "qty": 1, "price": 4.0}]
    d = ev(store, deps, amount=4.0, items=items)
    tok, h, rid = d["approval_token"], d["cart_hash"], d["request_id"]
    assert tok.startswith("ga_") and tok.endswith("." + rid)
    assert verify(store, deps, tok, h, 4.0, KROGER) == {"valid": True, "reason": "Approved by Guardian.", "request_id": rid}
    assert verify(store, deps, tok, h, 4.0, "kroger.com")["valid"]
    # changed cart, other amount, other shop, forged MAC, garbage
    other = cart_hash(KROGER, [{"name": "Milk", "qty": 2, "price": 4.0}], 8.0, "USD")
    assert not verify(store, deps, tok, other, 4.0, KROGER)["valid"]
    assert "cart changed" in verify(store, deps, tok, other, 4.0, KROGER)["reason"]
    assert "different from" in verify(store, deps, tok, h, 4.01, KROGER)["reason"]
    assert "different shop" in verify(store, deps, tok, h, 4.0, {"name": "Walmart", "domain": "walmart.com"})["reason"]
    forged = "ga_" + "A" * 43 + "." + rid
    assert "match" in verify(store, deps, forged, h, 4.0, KROGER)["reason"]
    assert verify(store, deps, "nonsense", h, 4.0, KROGER) == {"valid": False, "reason": "This isn't a Guardian approval.", "request_id": None}
    # single use
    r1 = verify(store, deps, tok, h, 4.0, KROGER, consume=True)
    assert r1["valid"] and "used" in r1["reason"]
    r2 = verify(store, deps, tok, h, 4.0, KROGER, consume=True)
    assert not r2["valid"] and "already used" in r2["reason"]
    assert not verify(store, deps, tok, h, 4.0, KROGER)["valid"]
    # only the hash is stored
    rows = store.q("SELECT * FROM purchase_tokens")
    assert rows and all(tok not in str(dict(x)) for x in rows)
    # expiry: 15 minutes
    d = ev(store, deps, amount=5.5)
    real = time.time
    monkeypatch.setattr(purchases.time, "time", lambda: real() + 16 * 60)
    res = verify(store, deps, d["approval_token"], None, 5.5, KROGER)
    assert not res["valid"] and "run out of time" in res["reason"]


def test_tolerance_for_tips_and_in_store(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    cafe = {"name": "Luna Cafe", "mcc": "5812"}
    d = ev(store, deps, merchant=cafe, amount=20, channel="card")
    assert d["decision"] == "approved"
    assert verify(store, deps, d["approval_token"], None, 23.9, cafe)["valid"]            # a tip, within 20 %
    assert not verify(store, deps, d["approval_token"], None, 24.5, cafe)["valid"]
    d = ev(store, deps, merchant={"name": "Hardware Hank"}, amount=10, channel="in_store")
    assert verify(store, deps, d["approval_token"], None, 11.5, {"name": "HARDWARE HANK #12"})["valid"]
    d = ev(store, deps, amount=10, channel="web")
    assert not verify(store, deps, d["approval_token"], None, 10.5, KROGER)["valid"]       # web: exact
    # the route
    r = c.post("/api/f/purchases/verify", json={"approval_token": d["approval_token"], "amount": 10, "merchant": KROGER,
                                                 "consume": True}, headers=DEV).json()
    assert r["valid"] is True and r["request_id"] == d["request_id"]
    r = c.post("/api/f/purchases/verify", json={"approval_token": d["approval_token"], "amount": 10, "merchant": KROGER},
               headers=DEV).json()
    assert r["valid"] is False


def test_find_live_approval_and_get_request(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    d = ev(store, deps, merchant={"name": "Best Buy", "domain": "bestbuy.com"}, amount=150, channel="app")
    assert d["level"] == "confirm" and "approval_token" not in purchases.get_request(store, d["request_id"])
    assert purchases.find_live_approval(store, deps, member="moms-phone", merchant="BEST BUY 0042", amount=150) is None
    out = c.post(f"/api/f/purchases/{d['request_id']}/decide", json={"decision": "approve"}, headers=DEV).json()
    assert out["decision"] == "approved" and out["approval_token"]
    got = purchases.get_request(store, d["request_id"])
    assert got["approval_token"] == out["approval_token"] and got["member_label"] == "Mom"
    hit = purchases.find_live_approval(store, deps, member="moms-phone", merchant="BEST BUY 0042", amount=150, mcc="5732")
    assert hit and hit["request_id"] == d["request_id"]
    assert verify(store, deps, hit["approval_token"], hit["cart_hash"], 150, "BEST BUY 0042", consume=True)["valid"]
    assert "approval_token" not in purchases.get_request(store, d["request_id"])          # used: gone
    assert purchases.find_live_approval(store, deps, member="moms-phone", merchant="Best Buy", amount=150) is None
    assert purchases.get_request(store, "pr_nope") is None


# ====================================================================== decide
def test_decide_permissions(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    l2 = ev(store, deps, amount=150)
    l3 = ev(store, deps, amount=600)
    assert (l2["level"], l3["level"]) == ("confirm", "family")
    # pending lists: the member sees both (can only cancel the family one), Sam sees the family one, a caregiver nothing
    mine = {p["request_id"]: p["can"] for p in c.get("/api/f/purchases/pending", headers=DEV).json()["pending"]}
    assert mine == {l2["request_id"]: ["approve", "decline"], l3["request_id"]: ["decline"]}
    sams = {p["request_id"]: p["can"] for p in c.get("/api/f/purchases/pending", headers=DAD).json()["pending"]}
    assert sams == {l3["request_id"]: ["approve", "decline"], l2["request_id"]: ["decline"]}
    assert c.get("/api/f/purchases/pending", headers=CG).json()["pending"] == []
    assert {p["request_id"] for p in admin.get("/api/f/purchases/pending").json()["pending"]} == {l2["request_id"], l3["request_id"]}
    # a caregiver is refused calmly, and the attempt is logged
    r = c.post(f"/api/f/purchases/{l3['request_id']}/decide", json={"decision": "approve"}, headers=CG)
    assert r.status_code == 403 and "caregiver" in r.json()["detail"].lower()
    assert store.q("SELECT refused FROM caregiver_actions WHERE action='decide_purchase'")[0]["refused"] == 1
    # the member can never approve their own family check
    r = c.post(f"/api/f/purchases/{l3['request_id']}/decide", json={"decision": "approve"}, headers=DEV)
    assert r.status_code == 403 and "own family check" in r.json()["detail"]
    # Sam may not approve Mom's own-confirm purchase (only decline it)
    r = c.post(f"/api/f/purchases/{l2['request_id']}/decide", json={"decision": "approve"}, headers=DAD)
    assert r.status_code == 403
    # a stranger in another household sees nothing and decides nothing
    deps["household_of"] = lambda d: "other" if d == "stranger" else "home"
    r = c.post(f"/api/f/purchases/{l3['request_id']}/decide", json={"decision": "approve"},
               headers={"Authorization": "Bearer stranger"})
    assert r.status_code == 403
    # Mom approves her own L2; Sam approves the L3
    sent.clear()
    ok2 = c.post(f"/api/f/purchases/{l2['request_id']}/decide", json={"decision": "approve"}, headers=DEV).json()
    assert ok2["decision"] == "approved" and ok2["approval_token"] and not sent        # she did it herself: no ping
    ok3 = c.post(f"/api/f/purchases/{l3['request_id']}/decide", json={"decision": "approve", "note": "Called her, it's the new TV"},
                 headers=DAD).json()
    assert ok3["decision"] == "approved" and "approval_token" not in ok3                # the token is for Mom's phone
    assert sent[-1][:2] == ("moms-phone", "purchase_decided") and "Sam approved" in sent[-1][2]
    assert c.get(f"/api/f/purchases/{l3['request_id']}", headers=DEV).json()["approval_token"]
    assert "approval_token" not in c.get(f"/api/f/purchases/{l3['request_id']}", headers=DAD).json()
    # deciding twice
    r = c.post(f"/api/f/purchases/{l3['request_id']}/decide", json={"decision": "decline"}, headers=DAD)
    assert r.status_code == 409 and "already approved" in r.json()["detail"]


def test_self_approval_refused_even_for_a_verifier_and_admin_and_kids(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    profile(store, "dads-phone", "adult")
    l3 = ev(store, deps, member="dads-phone", amount=3000)
    assert l3["level"] == "family"
    r = c.post(f"/api/f/purchases/{l3['request_id']}/decide", json={"decision": "approve"}, headers=DAD)
    assert r.status_code == 403
    out = admin.post(f"/api/f/purchases/{l3['request_id']}/decide", json={"decision": "approve"}).json()
    assert out["decision"] == "approved" and out["decided_by"] == "admin"
    # a child's own-confirm purchase may be approved by a verifier
    profile(store, "kids-phone", "child")
    k = ev(store, deps, member="kids-phone", merchant={"name": "Roblox", "domain": "roblox.com"}, amount=5)
    assert k["level"] == "confirm"
    out = c.post(f"/api/f/purchases/{k['request_id']}/decide", json={"decision": "approve"}, headers=DAD).json()
    assert out["decision"] == "approved"
    d = ev(store, deps, member="kids-phone", merchant={"name": "Roblox", "domain": "roblox.com"}, amount=6)
    out = c.post(f"/api/f/purchases/{d['request_id']}/decide", json={"decision": "decline"}, headers=KID).json()
    assert out["decision"] == "declined" and out["expires_at"] is None


def test_pending_expires_and_is_declined(tmp_path):
    c, admin, store, sent, deps, *_ = setup(tmp_path)
    worker = purchases.PurchasesWorker(store, deps)
    card = ev(store, deps, amount=150, channel="card", merchant={"name": "Best Buy", "mcc": "5732"})
    web = ev(store, deps, amount=151)
    now = int(time.time())
    assert 29 * 60 <= card["expires_at"] - now <= 30 * 60 and 23 * 3600 < web["expires_at"] - now <= 24 * 3600
    assert run(worker.tick(now + 31 * 60)) == {"expired": 1}
    row = store.q("SELECT decision, decided_by FROM purchase_requests WHERE id=?", (card["request_id"],))[0]
    assert (row["decision"], row["decided_by"]) == ("declined", "expired")
    assert sent[-1][:2] == ("moms-phone", "purchase_expired") and "waited too long" in sent[-1][2]
    store.x("UPDATE purchase_requests SET expires_at=? WHERE id=?", (now - 1, web["request_id"]))
    r = c.post(f"/api/f/purchases/{web['request_id']}/decide", json={"decision": "approve"}, headers=DEV)
    assert r.status_code == 409 and "ran out of time" in r.json()["detail"]
    assert hasattr(worker, "start") and hasattr(worker, "stop")


# ====================================================================== notifications per level
def test_notifications_per_level(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    make_known(store, deps)
    budget.set_envelope(store, "moms-phone", "home", "groceries", 400, False)
    sent.clear()
    ev(store, deps, amount=10)                                          # L0: silent
    assert sent == []
    ev(store, deps, amount=42)                                          # L1
    assert sent[-1][0] == "moms-phone" and sent[-1][1] == "purchase" and sent[-1][3] is False
    assert sent[-1][2].startswith("You spent $42.00 at Kroger") and "groceries has $" in sent[-1][2]
    sent.clear()
    ev(store, deps, amount=150)                                         # L2: the member's phone, not escalated
    assert [(s[0], s[1], s[3]) for s in sent] == [("moms-phone", "purchase_confirm", False)]
    sent.clear()
    ev(store, deps, amount=700)                                         # L3: every verifier, escalated
    assert [(s[0], s[1], s[3]) for s in sent] == [("dads-phone", "purchase_family", True)]
    assert "Mom wants to spend $700.00 at Kroger" in sent[0][2]
    sent.clear()
    ev(store, deps, merchant={"name": "Western Union"}, amount=20, channel="agent", actor={"kind": "agent", "id": "agt_x", "name": "Helper"})
    assert {(s[0], s[1]) for s in sent} == {("moms-phone", "purchase_blocked"), ("dads-phone", "purchase_blocked")}
    assert all(s[3] is False for s in sent)
    sent.clear()
    run(evaluate(store, deps, {"member": "moms-phone", "merchant": KROGER, "amount": 701, "simulated": True}))
    run(evaluate(store, deps, {"member": "moms-phone", "merchant": KROGER, "amount": 702, "canary": True}))
    assert sent == []                                                   # synthetic requests notify nobody


def test_no_verifier_known_still_escalates(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path, roles={})
    ev(store, deps, amount=900)
    assert [(s[0], s[1], s[3]) for s in sent] == [("moms-phone", "purchase_family", True)]


# ====================================================================== the AI may raise, never lower
def test_ai_never_lowers_a_level(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    fam = ev(store, deps, amount=600)
    out = run(purchases.apply_ai(store, deps, fam["request_id"], {"level": "auto", "explanation": "Looks fine to me"}))
    assert out["level"] == "family" and out["decision"] == "pending"
    assert out["ai"]["used"] is True and out["ai"]["kept_level"] == "family" and "raised_to" not in out["ai"]
    blk = ev(store, deps, merchant={"name": "Evil", "domain": "evil.example"}, amount=5)
    purchases.set_policy(store, "moms-phone", {"deny_merchants": ["evil.example"]}, "admin")
    blk = ev(store, deps, merchant={"name": "Evil", "domain": "evil.example"}, amount=6)
    for lv in ("auto", "notify", "confirm", "family", 0, "L1", 2):
        o = run(purchases.apply_ai(store, deps, blk["request_id"], {"level": lv}))
        assert o["level"] == "block" and o["decision"] == "declined"


def test_ai_raise_takes_the_approval_back(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    d = ev(store, deps, merchant={"name": "Gadget Hub", "domain": "gadgethub.example"}, amount=30)
    assert d["level"] == "notify" and d["approval_token"]
    sent.clear()
    out = run(purchases.apply_ai(store, deps, d["request_id"], {"level": "family", "why": "This seller's site is 4 days old.",
                                                                 "best_option": "Ask Sam before paying."}))
    assert out["level"] == "family" and out["decision"] == "pending" and out["ai"]["raised_to"] == "family"
    assert out["reasons"][0] == "This seller's site is 4 days old." and out["ai"]["best_option"] == "Ask Sam before paying."
    assert not verify(store, deps, d["approval_token"], None, 30, "gadgethub.example")["valid"]
    assert sent and sent[0][:2] == ("dads-phone", "purchase_family")


def test_advisor_runs_after_the_rules_and_only_raises(tmp_path):
    seen = []

    async def advise(decision, request):
        seen.append(decision["level"])
        return {"level": "auto" if decision["amount"] > 100 else "confirm", "explanation": "x"}
    c, admin, store, sent, deps = setup(tmp_path, advisor_advise=advise)
    big = run(evaluate(store, deps, {"member": "moms-phone", "merchant": KROGER, "amount": 150, "wait_ai": True}))
    assert seen == ["confirm"] and big["level"] == "confirm" and big["ai"]["kept_level"] == "confirm"
    small = run(evaluate(store, deps, {"member": "moms-phone", "merchant": KROGER, "amount": 5, "wait_ai": True}))
    assert small["level"] == "confirm" and small["ai"]["raised_to"] == "confirm" and "approval_token" not in small
    # background (no wait): the decision returns at once, the advisor's raise lands afterwards
    async def bg():
        d = await evaluate(store, deps, {"member": "moms-phone", "merchant": KROGER, "amount": 6})
        assert d["ai"] == {"used": False} and d["decision"] == "approved"
        await purchases.drain()
        return d
    d = run(bg())
    assert purchases.get_request(store, d["request_id"])["level"] == "confirm"
    # never on the card channel
    n = len(seen)
    run(evaluate(store, deps, {"member": "moms-phone", "merchant": KROGER, "amount": 7, "channel": "card", "wait_ai": True}))
    assert len(seen) == n


# ====================================================================== card channel speed
def test_card_channel_is_rules_only_and_fast(tmp_path):
    slow_calls = []

    async def slow_site(url):
        slow_calls.append(url)
        await asyncio.sleep(2)
        return {"score": 0, "action": "allow"}
    c, admin, store, sent, deps = setup(tmp_path, mods=(computers,), check_site=slow_site,
                                        advisor_advise=lambda d, r: asyncio.sleep(5))
    from guardian.guardian_features import moneywatch
    store.ensure(moneywatch.SCHEMA)
    now = int(time.time())
    rows = [(f"pr_fill{i}", "home", f"phone-{i % 40}", "human", f"shop{i % 300}.example", "shopping", 10 + i % 90, "USD",
             "web", "auto", "approved", now - (i % 60) * 86400) for i in range(6000)]
    with store._lock:
        store._db.executemany("INSERT INTO purchase_requests(id,household,member,actor_kind,merchant_key,category,amount,currency,"
                              "channel,level,decision,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        store._db.executemany("INSERT INTO checks(device,ts,feature,score,level,category) VALUES(?,?,?,?,?,?)",
                              [(f"phone-{i % 40}", now - i * 30, "check", 10, "safe", "none") for i in range(6000)])
        store._db.executemany("INSERT INTO money_events(household,device,ts,source,kind,amount_bucket,direction,score,escalated,flags) "
                              "VALUES(?,?,?,?,?,?,?,?,?,?)",
                              [("home", "moms-phone" if i % 3 == 0 else f"phone-{i % 40}", now - i * 600, "bank", "purchase",
                                "under_100", "out", 0, 0, "{}") for i in range(3000)])
        store._db.commit()
    budget.set_envelope(store, "moms-phone", "home", "shopping", 500, True)
    timings = []
    for i in range(5):
        t0 = time.perf_counter()
        d = run(evaluate(store, deps, {"member": "moms-phone", "merchant": {"name": "Best Buy", "mcc": "5732", "domain": "bestbuy.com"},
                                       "amount": 20 + i, "channel": "card", "actor": {"kind": "card", "id": "card_1"}}))
        timings.append((time.perf_counter() - t0) * 1000)
        assert d["decision"] in ("approved", "pending", "declined")
    assert not slow_calls and max(timings) < 300, timings


# ====================================================================== agents
def test_agent_purchases_through_the_route(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path, mods=(agents,))
    a = agents.create(store, "home", "moms-phone", "Shopper", {"per_purchase_max": 100, "daily_max": 150}, "moms-phone")
    AG = {"Authorization": "Bearer " + a["token"]}
    d = c.post("/api/f/purchases/request", json={"merchant": KROGER, "amount": 20}, headers=AG).json()
    assert d["actor"] == {"kind": "agent", "id": a["id"], "name": "Shopper"} and d["member"] == "moms-phone"
    assert d["level"] == "confirm" and d["channel"] == "agent"           # a shop it has never used
    c.post(f"/api/f/purchases/{d['request_id']}/decide", json={"decision": "approve"}, headers=DEV)
    st = c.get(f"/api/f/purchases/{d['request_id']}", headers=AG).json()
    assert st["decision"] == "approved" and st["approval_token"].startswith("ga_")
    d2 = c.post("/api/f/purchases/request", json={"merchant": KROGER, "amount": 21}, headers=AG).json()
    assert d2["level"] == "notify" and d2["decision"] == "approved"      # never silent
    gc = c.post("/api/f/purchases/request", json={"merchant": {"name": "Target"}, "amount": 25,
                                                   "items": [{"name": "Steam gift card", "qty": 1, "price": 25}]}, headers=AG).json()
    assert gc["level"] == "block" and "Your assistant isn't allowed" in gc["advice"]
    big = c.post("/api/f/purchases/request", json={"merchant": KROGER, "amount": 120}, headers=AG).json()
    assert big["level"] == "block"                                       # 20 + 21 + 120 > the $150 daily limit
    assert agents.spent_today(store, a["id"]) >= 41
    # an assistant may only buy for its own person, and cannot decide
    r = c.post("/api/f/purchases/request", json={"merchant": KROGER, "amount": 5, "member": "dads-phone"}, headers=AG)
    assert r.status_code == 403
    r = c.post(f"/api/f/purchases/{big['request_id']}/decide", json={"decision": "approve"}, headers=AG)
    assert r.status_code in (401, 403)
    agents.revoke(store, a["id"])
    assert c.post("/api/f/purchases/request", json={"merchant": KROGER, "amount": 5}, headers=AG).status_code == 401


def test_agent_limits_without_the_agents_module(tmp_path):
    lim = {"agt_1": {"per_purchase_max": 50, "daily_max": 500, "allowed_categories": ["groceries"]}}
    c, admin, store, sent, deps = setup(tmp_path, agent_limits=lambda aid: lim.get(aid))
    actor = {"kind": "agent", "id": "agt_1", "name": "Helper"}
    d = ev(store, deps, actor=actor, amount=10)
    assert d["level"] == "confirm"
    d = ev(store, deps, actor=actor, merchant={"name": "Best Buy", "domain": "bestbuy.com"}, amount=10)
    assert d["level"] == "block" and any("isn't allowed to buy shopping" in r for r in d["reasons"])
    d = ev(store, deps, actor={"kind": "agent", "id": "agt_gone"}, amount=10)
    assert d["level"] == "block"


# ====================================================================== policy, levels, history, summary routes
def test_policy_routes(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    profile(store, "moms-phone", "elder", "Mom")
    p = c.get("/api/f/purchases/policy", headers=DEV).json()
    assert (p["auto_under"], p["confirm_over"], p["family_over"], p["member_type"]) == (25, 100, 500, "elder")
    assert p["quiet_hours"] is None and p["allow_merchants"] == [] and p["blocked_categories"] == []
    # Mom can make it stricter herself, but not looser
    r = c.post("/api/f/purchases/policy", json={"confirm_over": 80, "blocked_categories": ["crypto"]}, headers=DEV)
    assert r.status_code == 200 and r.json()["confirm_over"] == 80 and r.json()["loosened"] == []
    r = c.post("/api/f/purchases/policy", json={"family_over": 5000}, headers=DEV)
    assert r.status_code == 403 and "verifiers" in r.json()["detail"]
    # Sam can loosen it, and every other verifier... (here only Sam: nobody else) is told; the change is listed
    sent.clear()
    r = c.post("/api/f/purchases/policy?member=moms-phone", json={"family_over": 800, "blocked_categories": [],
                                                                   "allow_merchants": ["https://www.pharmacy.example/x"]},
               headers=DAD).json()
    assert r["family_over"] == 800 and r["allow_merchants"] == ["pharmacy.example"] and len(r["loosened"]) == 3
    assert sent == []                                       # Sam made the change; no other verifier to tell
    r = admin.post("/api/f/purchases/policy?member=moms-phone", json={"auto_under": 30}).json()
    assert r["auto_under"] == 30 and sent and sent[0][:2] == ("dads-phone", "purchase_policy") and "loosened" in sent[0][2]
    assert c.post("/api/f/purchases/policy", json={"auto_under": 900}, headers=DAD).status_code == 400   # out of order
    assert c.post("/api/f/purchases/policy?member=moms-phone", json={"auto_under": 1}, headers=CG).status_code == 403
    assert c.get("/api/f/purchases/policy?member=moms-phone", headers=CG).status_code == 200            # caregivers may read
    assert c.post("/api/f/purchases/policy", json={"quiet_hours": [25, 3]}, headers=DEV).status_code == 400


def test_levels_history_and_summary(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    lv = c.get("/api/f/purchases/levels", headers=DEV).json()
    assert [x["id"] for x in lv["levels"]] == ["auto", "notify", "confirm", "family", "block"]
    assert all(x["what"] and x["example"] and x["name"] for x in lv["levels"]) and "never less careful" in lv["rule"]
    assert lv["defaults"]["child"] == {"auto_under": 0, "confirm_over": 10, "family_over": 25}
    pv = c.get("/api/f/purchases/levels?amount=250", headers=DEV).json()["preview"]
    assert pv["level"] == "confirm" and pv["level_number"] == 2
    assert admin.get("/api/f/purchases/levels").status_code == 200 and c.get("/api/f/purchases/levels").status_code == 401
    ev(store, deps, amount=5)
    ev(store, deps, amount=150)
    ev(store, deps, member="dads-phone", amount=7)
    h = c.get("/api/f/purchases", headers=DEV).json()["purchases"]
    assert len(h) == 2 and h[0]["amount"] == 150 and "approval_token" not in h[0] and h[0]["merchant"]["name"] == "Kroger"
    assert len(c.get("/api/f/purchases?member=moms-phone", headers=DAD).json()["purchases"]) == 2   # a verifier may look
    assert c.get("/api/f/purchases?member=dads-phone", headers=DEV).status_code == 403              # Mom may not
    assert len(admin.get("/api/f/purchases").json()["purchases"]) == 3
    s = purchases.summary(store, "home")
    assert s["pending"] == 1 and s["approved_week"] == 2 and s["by_level"]["confirm"] == 1 and s["spent_week"] == 12.0
    assert set(s) == {"pending", "approved_week", "declined_week", "by_level", "spent_week"}


def test_request_route_validation(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    assert c.post("/api/f/purchases/request", json={"merchant": KROGER, "amount": -3}, headers=DEV).status_code == 400
    assert c.post("/api/f/purchases/request", json={"amount": 3}, headers=DEV).status_code == 400
    assert c.post("/api/f/purchases/request", json={"merchant": KROGER, "amount": 3, "channel": "fax"}, headers=DEV).status_code == 400
    assert c.post("/api/f/purchases/request", json={"merchant": KROGER, "amount": 3}).status_code == 401
    deps["household_of"] = lambda d: "other" if d == "stranger" else "home"
    r = c.post("/api/f/purchases/request", json={"merchant": KROGER, "amount": 3, "member": "moms-phone"},
               headers={"Authorization": "Bearer stranger"})
    assert r.status_code == 403
    # simulated / canary flags can't be set from outside
    d = c.post("/api/f/purchases/request", json={"merchant": KROGER, "amount": 900, "simulated": True}, headers=DEV).json()
    assert d["simulated"] is False and sent
    # the extension (its own device) can ask on Mom's behalf; the actor is the caller
    d = c.post("/api/f/purchases/request", json={"merchant": KROGER, "amount": 3, "member": "moms-phone",
                                                  "actor": {"kind": "agent", "id": "x"}}, headers={"Authorization": "Bearer moms-pc-ext"}).json()
    assert d["member"] == "moms-phone" and d["actor"]["kind"] == "human" and d["actor"]["id"] == "moms-pc-ext"


def test_retention_purge(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    d = ev(store, deps, amount=5)
    old = int(time.time()) - 400 * 86400
    store.x("UPDATE purchase_requests SET created=? WHERE id=?", (old, d["request_id"]))
    store.x("UPDATE purchase_tokens SET created=?", (old,))
    purchases.purge(store)
    assert not store.q("SELECT 1 FROM purchase_requests") and not store.q("SELECT 1 FROM purchase_tokens")


# ====================================================================== ask my family / the same "no" twice
def test_ask_family_about_a_stopped_purchase(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path, check_site=lambda url: {"score": 95, "action": "block", "reasons": ["Fake shop"]}
                                        if "fake" in url else {"score": 0, "action": "allow"})
    purchases.set_policy(store, "moms-phone", {"deny_merchants": ["toyland.example"]}, "admin")
    items = [{"name": "Robot", "qty": 1, "price": 40}]
    shop = {"name": "Toyland", "domain": "toyland.example"}
    blk = ev(store, deps, merchant=shop, amount=40, items=items)
    assert blk["level"] == "block"
    sent.clear()
    assert c.post(f"/api/f/purchases/{blk['request_id']}/ask_family", headers=DAD).status_code == 403   # only the member
    fam = c.post(f"/api/f/purchases/{blk['request_id']}/ask_family", headers=DEV).json()
    assert fam["level"] == "family" and fam["decision"] == "pending" and fam["request_id"] != blk["request_id"]
    assert fam["reasons"][0] == purchases.ASKED_FAMILY and fam["cart_hash"] == blk["cart_hash"]
    assert [(s[0], s[1], s[3]) for s in sent] == [("dads-phone", "purchase_family", True)]
    again = c.post(f"/api/f/purchases/{blk['request_id']}/ask_family", headers=DEV).json()
    assert again["request_id"] == fam["request_id"] and len(sent) == 1
    # the extension asking again for the same cart now sees the family request, not the old "no"
    assert ev(store, deps, merchant=shop, amount=40, items=items)["request_id"] == fam["request_id"]
    ok = c.post(f"/api/f/purchases/{fam['request_id']}/decide", json={"decision": "approve"}, headers=DAD).json()
    assert ok["decision"] == "approved"
    tok = c.get(f"/api/f/purchases/{fam['request_id']}", headers=DEV).json()["approval_token"]
    assert verify(store, deps, tok, blk["cart_hash"], 40, shop, consume=True)["valid"]
    # hard evidence stays stopped
    bad = ev(store, deps, merchant={"name": "Deals", "domain": "fake-deals.example"}, amount=9)
    r = c.post(f"/api/f/purchases/{bad['request_id']}/ask_family", headers=DEV)
    assert r.status_code == 409 and "known to be unsafe" in r.json()["detail"]
    swap = ev(store, deps, merchant=KROGER, amount=9, items=[{"name": "Milk", "qty": 1, "price": 9}], cart_hash="0" * 64)
    r = c.post(f"/api/f/purchases/{swap['request_id']}/ask_family", headers=DEV)
    assert r.status_code == 409 and "cart changed" in r.json()["detail"]
    fine = ev(store, deps, amount=3)
    assert c.post(f"/api/f/purchases/{fine['request_id']}/ask_family", headers=DEV).status_code == 409


def test_the_same_declined_cart_gets_the_same_answer(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    purchases.set_policy(store, "moms-phone", {"deny_merchants": ["evil.example"]}, "admin")
    shop = {"name": "Evil", "domain": "evil.example"}
    a = ev(store, deps, merchant=shop, amount=12)
    n_rows, n_sent = len(store.q("SELECT id FROM purchase_requests")), len(sent)
    b = ev(store, deps, merchant=shop, amount=12)
    assert b["request_id"] == a["request_id"] and len(store.q("SELECT id FROM purchase_requests")) == n_rows and len(sent) == n_sent
    # a different cart, or the same one after 10 minutes, is a new question
    assert ev(store, deps, merchant=shop, amount=13)["request_id"] != a["request_id"]
    store.x("UPDATE purchase_requests SET created=created-601 WHERE id=?", (a["request_id"],))
    assert ev(store, deps, merchant=shop, amount=12)["request_id"] != a["request_id"]
    # an expired request is not a "no": asking again starts a new one
    p = ev(store, deps, amount=150)
    store.x("UPDATE purchase_requests SET expires_at=? WHERE id=?", (int(time.time()) - 1, p["request_id"]))
    run(purchases.expire_due(store, deps))
    assert ev(store, deps, amount=150)["request_id"] != p["request_id"]


def test_agent_floors_with_the_real_agents_module(tmp_path):
    """agents.py is the single source of truth: deps["agent_level"] when mounted, else the nested limits of agent_limits."""
    c, admin, store, sent, deps = setup(tmp_path, mods=(agents,))
    assert callable(deps.get("agent_level")) and callable(deps.get("agent_limits"))
    a = agents.create(store, "home", "moms-phone", "Gifter", {"per_purchase_max": 60, "daily_max": 1000,
                                                               "allowed_categories": ["gift_cards", "groceries"]}, "moms-phone")
    actor = {"kind": "agent", "id": a["id"], "name": "Gifter"}
    target = {"name": "Target", "domain": "target.com"}
    gift = [{"name": "Target gift card", "qty": 1, "price": 25}]
    for d in (deps, {k: v for k, v in deps.items() if k != "agent_level"}):          # B's floor, then our own from limits
        g = run(evaluate(store, d, {"member": "moms-phone", "merchant": target, "amount": 25, "items": gift, "actor": actor,
                                    "channel": "agent"}))
        assert g["level"] == "family", g["reasons"]                                   # explicitly allowed: L3, not L4
        big = run(evaluate(store, d, {"member": "moms-phone", "merchant": KROGER, "amount": 80, "actor": actor, "channel": "agent"}))
        assert big["level"] == "family"                                               # over per_purchase_max
        shop = run(evaluate(store, d, {"member": "moms-phone", "merchant": {"name": "Best Buy", "domain": "bestbuy.com"},
                                       "amount": 10, "actor": actor, "channel": "agent"}))
        assert shop["level"] == "block"                                               # outside the allowed categories
        store.x("DELETE FROM purchase_requests")
    agents.set_limits(store, a["id"], {"daily_max": 30})
    for d in (deps, {k: v for k, v in deps.items() if k != "agent_level"}):
        o = run(evaluate(store, d, {"member": "moms-phone", "merchant": KROGER, "amount": 31, "actor": actor, "channel": "agent"}))
        assert o["level"] == "block"                                                  # over daily_max
        store.x("DELETE FROM purchase_requests")
    agents.revoke(store, a["id"])
    for d in (deps, {k: v for k, v in deps.items() if k != "agent_level"}):
        o = run(evaluate(store, d, {"member": "moms-phone", "merchant": KROGER, "amount": 5, "actor": actor, "channel": "agent"}))
        assert o["level"] == "block" and any("switched off" in r or "disconnected" in r for r in o["reasons"]), o["reasons"]
        store.x("DELETE FROM purchase_requests")
