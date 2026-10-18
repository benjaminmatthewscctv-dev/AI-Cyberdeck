"""Guardian 2 (Part 4): budget categories (bundled ISO 18245 MCC table), envelopes, check(), insights and suggestions."""
import asyncio
import json
import time

from features_harness import DAD, DEV, build
from guardian.guardian_features import assurance, budget, moneywatch, people, purchases
from guardian.guardian_features.budget import categorize, check

CG = {"Authorization": "Bearer cg-phone"}
ROLES = {"moms-phone": "owner", "dads-phone": "verifier", "cg-phone": "caregiver"}


def setup(tmp_path, **extra):
    c, admin, store, sent, deps, _ = build(tmp_path, people, budget, purchases,
                                           extra_deps={"roles_of": lambda h: dict(ROLES), **extra})
    store.ensure(moneywatch.SCHEMA)
    return c, admin, store, sent, deps


def approved(store, member, category, amount, ts=None, synthetic=0, rid=None):
    store.x("INSERT INTO purchase_requests(id,household,member,actor_kind,merchant_key,category,amount,currency,channel,level,"
            "decision,created,synthetic) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid or f"pr_t{time.perf_counter_ns()}", "home", member, "human", "shop", category, amount, "USD", "web", "auto",
             "approved", int(ts or time.time()), synthetic))


# ---------------- categories ----------------
def test_mcc_table_is_well_formed():
    t = json.loads(budget.DATA.read_text(encoding="utf-8"))
    assert t["categories"] == list(budget.CATEGORIES) and "ISO 18245" in t["source"]
    assert len(t["codes"]) >= 250 and all(len(k) == 4 and k.isdigit() for k in t["codes"])
    assert all(v["category"] in budget.CATEGORIES and v["label"] for v in t["codes"].values())
    rs = t["ranges"]
    assert all(a["to"] < b["from"] for a, b in zip(rs, rs[1:])) and rs[0]["from"] <= 742 and rs[-1]["to"] == 9999
    assert budget.mcc_lookup("5411")["category"] == "groceries"
    assert budget.mcc_lookup(5812)["category"] == "dining" and budget.mcc_lookup("742")["mcc"] == "0742"
    assert budget.mcc_lookup("3058")["category"] == "travel"            # an airline code, from its range
    assert budget.mcc_lookup("6051")["category"] == "crypto" and budget.mcc_lookup("4829")["category"] == "money_transfer"
    assert budget.mcc_lookup("6540")["category"] == "gift_cards" and budget.mcc_lookup("abc") is None


def test_categorize_order():
    assert categorize({"name": "Kroger #554", "mcc": "5411"}, []) == "groceries"
    assert categorize({"name": "Something", "mcc": "5814"}, []) == "dining"
    assert categorize({"name": "Shop", "domain": "www.netflix.com"}, []) == "subscriptions"
    assert categorize({"domain": "checkout.doordash.com"}, []) == "dining"
    assert categorize({"name": "Joe's Pizzeria"}, []) == "dining"
    assert categorize({"name": "Walgreens"}, []) == "health"
    assert categorize({"name": "Cash & Carry"}, []) == "other"           # one word of a name never makes it risky
    assert categorize({"name": "Corner store"}, [{"name": "x", "category": "kids"}, {"name": "y", "category": "kids"},
                                                 {"name": "z", "category": "health"}]) == "kids"
    # risk first: a gift card in the cart at a grocery store is a gift card purchase
    assert categorize({"name": "Kroger", "mcc": "5411"}, [{"name": "Apple Gift Card $100"}]) == "gift_cards"
    assert categorize({"name": "Bitcoin Depot"}, []) == "crypto" and categorize({"name": "Western Union"}, []) == "money_transfer"
    assert categorize({"domain": "coinbase.com"}, []) == "crypto"
    assert categorize({"name": "Mystery LLC"}, []) == "other"


def test_advisor_guess_is_cached_and_never_risky_by_itself(tmp_path):
    calls = []

    def guess(merchant, items):
        calls.append(merchant["name"])
        return "entertainment"
    c, admin, store, sent, deps = setup(tmp_path, advisor_categorize=guess)
    m = {"name": "Zorblax Arcade Co"}
    assert categorize(m, []) == "other"
    assert asyncio.run(budget.guess_category(store, deps, m, [])) == "entertainment"
    assert asyncio.run(budget.guess_category(store, deps, m, [])) == "entertainment" and len(calls) == 1
    assert categorize(m, []) == "entertainment"
    assert store.q("SELECT category, source FROM budget_merchant_cats")[0]["source"] == "advisor"
    assert asyncio.run(budget.guess_category(store, {"advisor_categorize": lambda m, i: "bananas"}, {"name": "Q"}, [])) is None


# ---------------- check() ----------------
def test_check_levels_and_types(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    assert check(store, "moms-phone", "groceries", 50) == {"envelope": None, "spent": 0.0, "limit": None, "after": 50.0,
                                                           "level_hint": "auto", "scope": None, "estimated": False,
                                                           "month": budget.month_bounds()["label"]}
    budget.set_envelope(store, "moms-phone", "home", "groceries", 100, False)
    approved(store, "moms-phone", "groceries", 60)
    approved(store, "moms-phone", "groceries", 500, synthetic=1)           # a simulated tap never counts
    approved(store, "moms-phone", "dining", 500)                          # another category
    assert check(store, "moms-phone", "groceries", 10)["level_hint"] == "auto"          # 70 %
    r = check(store, "moms-phone", "groceries", 20)                                      # 80 %
    assert r["level_hint"] == "notify" and r["spent"] == 60 and r["after"] == 80 and r["envelope"] == "groceries"
    assert check(store, "moms-phone", "groceries", 45)["level_hint"] == "confirm"        # 105 %
    assert check(store, "moms-phone", "groceries", 61)["level_hint"] == "family"         # 121 %, elder (the default)
    store.ensure(assurance.SCHEMA)
    assurance.set_profile(store, "home", "moms-phone", "adult", None)
    assert check(store, "moms-phone", "groceries", 61)["level_hint"] == "confirm"
    for t in ("teen", "child"):
        assurance.set_profile(store, "home", "moms-phone", t, None)
        assert check(store, "moms-phone", "groceries", 61)["level_hint"] == "family"
    # last month does not count
    approved(store, "moms-phone", "groceries", 90, ts=budget.month_bounds()["start"] - 3600)
    assert check(store, "moms-phone", "groceries", 0)["spent"] == 60


def test_household_envelope_and_rollover(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    budget.set_envelope(store, None, "home", "dining", 200, False)
    approved(store, "moms-phone", "dining", 100)
    approved(store, "dads-phone", "dining", 70)
    r = check(store, "moms-phone", "dining", 20)
    assert r["scope"] == "household" and r["spent"] == 170 and r["level_hint"] == "notify"
    # a member's own envelope wins over the household's
    budget.set_envelope(store, "moms-phone", "home", "dining", 500, False)
    assert check(store, "moms-phone", "dining", 20)["scope"] == "member"
    # rollover: last month's unspent amount is added once
    budget.set_envelope(store, "dads-phone", "home", "travel", 100, True)
    approved(store, "dads-phone", "travel", 30, ts=budget.month_bounds()["start"] - 86400)
    assert check(store, "dads-phone", "travel", 10)["limit"] == 170
    ov = budget.overview(store, "dads-phone", "home")
    row = [e for e in ov["envelopes"] if e["category"] == "travel"][0]
    assert row["rollover"] is True and row["rollover_amount"] == 70 and row["base_limit"] == 100


def test_spend_sources_moneywatch_estimates_and_no_double_count(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    now = int(time.time())
    month = budget.month_bounds()
    if now - month["start"] < 7200 or month["end"] - now < 60:                       # keep every row inside this month
        now = month["start"] + 7200
    budget.record_spend(store, "moms-phone", "groceries", 12.5, source="card", ref="auth_1", ts=now)
    mw = "INSERT INTO money_events(household,device,ts,source,app,kind,amount_bucket,direction,score,escalated,flags) VALUES(?,?,?,?,?,?,?,?,?,?,?)"
    store.x(mw, ("home", "moms-phone", now - 3600, "retailer", "com.kroger.mobile", "purchase", "100_999", "out", 0, 0, "{}"))
    store.x(mw, ("home", "moms-phone", now - 60, "retailer", None, "gift_card", "under_100", None, 30, 0, "{}"))
    store.x(mw, ("home", "moms-phone", now - 60, "bank", None, "transfer", "1000_4999", "in", 0, 0, "{}"))       # money in: no
    store.x(mw, ("home", "moms-phone", now - 60, "bank", None, "login", None, None, 0, 0, "{}"))
    # the bank's notification of a purchase Guardian approved two minutes earlier is the same purchase
    approved(store, "moms-phone", "shopping", 250, ts=now - 180)
    store.x(mw, ("home", "moms-phone", now - 60, "bank", None, "purchase", "100_999", "out", 0, 0, "{}"))
    s = budget.spend_by_category(store, month["start"], month["end"], member="moms-phone")
    assert s["groceries"] == {"spent": 562.5, "estimated": True}          # 12.50 card + Kroger app midpoint 550
    assert s["gift_cards"] == {"spent": 50.0, "estimated": True}
    assert s["shopping"] == {"spent": 250.0, "estimated": False} and "money_transfer" not in s
    assert "other" not in s                                                # the duplicate bank note was skipped


# ---------------- routes ----------------
def test_budget_routes_and_permissions(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    r = c.post("/api/f/budget", json={"category": "groceries", "limit": 300, "rollover": True}, headers=DEV).json()
    assert r == {"ok": True, "category": "groceries", "limit": 300.0, "rollover": True, "member": "moms-phone"}
    approved(store, "moms-phone", "groceries", 120)
    approved(store, "moms-phone", "gift_cards", 50)
    b = c.get("/api/f/budget", headers=DEV).json()
    assert b["month"] == budget.month_bounds()["label"] and b["member"] == "moms-phone"
    env = b["envelopes"][0]
    assert {"category", "limit", "spent", "remaining", "projected", "rollover"} <= set(env)
    assert env["category"] == "groceries" and env["spent"] == 120 and env["remaining"] == env["limit"] - 120
    assert b["total"]["spent"] == 120 and b["total"]["spent_all"] == 170
    assert b["unbudgeted"][0]["category"] == "gift_cards" and b["categories"] == list(budget.CATEGORIES)
    # the household's own envelope
    assert c.post("/api/f/budget", json={"member": "household", "category": "utilities", "limit": 250}, headers=DEV).status_code == 200
    assert c.get("/api/f/budget?member=household", headers=DAD).json()["envelopes"][0]["category"] == "utilities"
    # who may see / change
    assert c.get("/api/f/budget?member=moms-phone", headers=DAD).status_code == 200          # a verifier
    assert c.get("/api/f/budget?member=moms-phone", headers=CG).status_code == 200           # a caregiver may read
    assert c.get("/api/f/budget?member=dads-phone", headers=DEV).status_code == 403          # Mom can't see Sam's
    assert c.post("/api/f/budget", json={"member": "moms-phone", "category": "dining", "limit": 50}, headers=DAD).status_code == 200
    assert c.post("/api/f/budget", json={"member": "dads-phone", "category": "dining", "limit": 50}, headers=DEV).status_code == 403
    r = c.post("/api/f/budget", json={"member": "moms-phone", "category": "dining", "limit": 50}, headers=CG)
    assert r.status_code == 403 and "caregiver" in r.json()["detail"].lower()
    assert c.post("/api/f/budget", json={"category": "yachts", "limit": 5}, headers=DEV).status_code == 400
    assert c.post("/api/f/budget", json={"category": "dining", "limit": "lots"}, headers=DEV).status_code == 400
    assert admin.get("/api/f/budget?member=moms-phone").json()["member"] == "moms-phone"
    assert c.get("/api/f/budget").status_code == 401
    # limit 0 removes the envelope
    assert c.post("/api/f/budget", json={"category": "dining", "limit": 0}, headers=DEV).json()["removed"] is True
    envs = c.get("/api/f/budget", headers=DEV).json()["envelopes"]                  # + the household's own
    assert [(e["category"], e["scope"]) for e in envs] == [("groceries", "member"), ("utilities", "household")]


def test_insights_rules_cached_and_advisor(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    budget.set_envelope(store, "moms-phone", "home", "dining", 100, False)
    approved(store, "moms-phone", "dining", 140)
    approved(store, "moms-phone", "crypto", 40)
    i = c.get("/api/f/budget/insights", headers=DEV).json()
    assert i["source"] == "rules" and i["cached"] is False
    assert any("over its $100.00 limit" in x for x in i["insights"]) and any("crypto" in x for x in i["insights"])
    assert c.get("/api/f/budget/insights", headers=DEV).json()["cached"] is True
    c2, _, store2, _, deps2 = setup(tmp_path / "b", advisor_budget_insights=lambda m, facts: {
        "insights": [f"You have {len(facts['envelopes'])} budget."]})
    budget.set_envelope(store2, "moms-phone", "home", "dining", 100, False)
    i2 = c2.get("/api/f/budget/insights", headers=DEV).json()
    assert i2 == {"member": "moms-phone", "day": i2["day"], "insights": ["You have 1 budget."], "source": "advisor", "cached": False}
    c3, _, store3, _, _ = setup(tmp_path / "c", advisor_budget_insights=lambda m, f: 1 / 0)     # a broken advisor: rules
    assert c3.get("/api/f/budget/insights", headers=DEV).json()["source"] == "rules"


def test_suggest_rules_and_advisor(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    assert c.post("/api/f/budget/suggest", json={}, headers=DEV).json()["suggestions"] == []
    now = int(time.time())
    for d in range(0, 90, 10):
        approved(store, "moms-phone", "groceries", 100, ts=now - d * 86400)      # 900 over 90 days = 300 a month
    approved(store, "moms-phone", "gift_cards", 200, ts=now - 86400)             # never budgeted for
    s = c.post("/api/f/budget/suggest", json={}, headers=DEV).json()
    assert s["source"] == "rules" and s["days"] == 90 and "accept" in s["note"]
    assert s["suggestions"] == [{"category": "groceries", "label": "groceries", "limit": 330.0, "average": 300.0,
                                 "why": s["suggestions"][0]["why"]}]
    c2, _, store2, _, _ = setup(tmp_path / "b", advisor_budget_suggest=lambda m, h: [
        {"category": "dining", "limit": 120, "why": "You eat out on Fridays."}, {"category": "nope", "limit": 5},
        {"category": "health", "limit": -1}])
    s2 = c2.post("/api/f/budget/suggest", json={}, headers=DEV).json()
    assert s2["source"] == "advisor" and [x["category"] for x in s2["suggestions"]] == ["dining"]
    assert c.post("/api/f/budget/suggest", json={"member": "dads-phone"}, headers=DEV).status_code == 403


def test_summary_shape(tmp_path):
    c, admin, store, sent, deps = setup(tmp_path)
    budget.set_envelope(store, None, "home", "utilities", 200, False)
    approved(store, "moms-phone", "utilities", 80)
    s = budget.summary(store, "home")
    assert s["envelopes"] == 1 and s["spent_month"] == 80 and s["month"] == budget.month_bounds()["label"]
