"""Area 5: child profile, gaming-scam category, purchase alerts to the parents' phones, kid card, dashboard tile."""
import sqlite3

from features_harness import KID, build
from guardian.guardian_addons.categories import CATEGORIES, GAMING_SCAMS_RE, CategoryStore
from guardian.guardian_features import kids



def _cats(tmp_path):
    return CategoryStore(sqlite3.connect(":memory:", check_same_thread=False), tmp_path)


# ---------------- category ----------------
def test_gaming_scams_category_is_bundled_off_by_default_and_matches(tmp_path):
    assert "gaming_scams" in CATEGORIES and CATEGORIES["gaming_scams"]["url"] is None
    s = _cats(tmp_path)
    assert s.info["gaming_scams"]["entries"] >= 150
    assert s.match("freerobuxdimashh.000webhostapp.com") is None                      # off by default
    s.set_enabled("gaming_scams", True)
    assert s.match("freerobuxdimashh.000webhostapp.com") == "gaming_scams"            # listed host
    assert s.match("www.free-robux-now.example") == "gaming_scams"                     # regex: free-robux
    assert s.match("robux-gen.example") == "gaming_scams"
    assert s.match("vbucks-free.example") == "gaming_scams"
    assert s.match("get.skinswap.example") == "gaming_scams"
    assert s.match("fortnite-free.example") == "gaming_scams"
    assert s.match("roblox.com") is None and s.match("www.fortnite.com") is None       # the real games
    assert s.match("skincare-shop.example") is None
    assert GAMING_SCAMS_RE.search("free-primogems.example")
    assert "gaming_scams" in [v["key"] for v in s.view()] and "bundled" in [v for v in s.view() if v["key"] == "gaming_scams"][0]["source"]


# ---------------- profile ----------------
def test_child_profile_switches_the_category_on_and_off(tmp_path):
    cats = _cats(tmp_path)
    c, admin, store, sent, deps, _ = build(tmp_path, kids, extra_deps={"categories": cats})
    assert c.get("/api/f/kids/profile", headers=KID).json()["child"] is False
    r = c.post("/api/f/kids/profile", json={"child": True, "label": "Ellie", "purchase_limit": 10}, headers=KID).json()
    assert r == {"child": True, "label": "Ellie", "purchase_limit": 10.0, "gaming_scams": True, "wanted": True}
    assert "gaming_scams" in cats.enabled
    g = c.get("/api/f/kids/profile", headers=KID).json()
    assert g["child"] and g["label"] == "Ellie" and g["gaming_scams"] is True
    assert c.post("/api/f/kids/profile", json={"child": False}, headers=KID).json()["gaming_scams"] is False
    assert "gaming_scams" not in cats.enabled


def test_profile_without_category_store_records_the_wish(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, kids)
    r = c.post("/api/f/kids/profile", json={"child": True}, headers=KID).json()
    assert r["gaming_scams"] is None and r["wanted"] is True and r["purchase_limit"] == kids.DEFAULT_LIMIT
    assert kids.gaming_scams_wanted(store, "home") is True
    assert c.get("/api/f/kids/profile", headers=KID).json()["gaming_scams_wanted"] is True


# ---------------- purchases ----------------
def test_purchase_over_limit_tells_the_parents_not_the_child(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, kids)
    store.touch_device("moms-phone")
    store.touch_device("dads-phone")
    c.post("/api/f/kids/profile", json={"child": True, "label": "Ellie", "purchase_limit": 10}, headers=KID)
    ok = c.post("/api/f/kids/purchase", json={"app": "Roblox", "amount": 4.99}, headers=KID).json()
    assert ok["alert"] is False and not sent
    r = c.post("/api/f/kids/purchase", json={"app": "Roblox", "amount": 12.99, "currency": "USD"}, headers=KID).json()
    assert r["alert"] is True and "$12.99" in r["message"] and "parents have been told" in r["message"]
    assert sorted(s[0] for s in sent) == ["dads-phone", "moms-phone"]                  # every parent phone, not the child
    assert all(s[1] == "purchase" and s[3] is False and "Ellie" in s[2] and "Roblox" in s[2] for s in sent)
    sent.clear()
    c.post("/api/f/kids/purchase", json={"app": "Roblox", "amount": 49.99}, headers=KID)
    assert sent and all(s[3] is True for s in sent)                                     # >= 3x the limit escalates
    # privacy: only flagged purchases keep the app name
    rows = store.q("SELECT app, over_limit FROM kid_purchases ORDER BY id")
    assert [(r["app"], r["over_limit"]) for r in rows] == [(None, 0), ("Roblox", 1), ("Roblox", 1)]


def test_household_devices_hook_and_no_profile(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, kids, extra_deps={"household_devices": lambda h: ["moms-phone", "kids-phone", "grans-phone"]})
    r = c.post("/api/f/kids/purchase", json={"app": "x", "amount": 99}, headers=KID).json()
    assert r["alert"] is False and "not set up as a child" in r["message"] and not sent
    c.post("/api/f/kids/profile", json={"child": True, "purchase_limit": 5}, headers=KID)
    c.post("/api/f/kids/purchase", json={"app": "Fortnite", "amount": 9}, headers=KID)
    assert sorted(s[0] for s in sent) == ["grans-phone", "moms-phone"]


def test_card_and_summary(tmp_path):
    cats = _cats(tmp_path)
    c, admin, store, sent, deps, _ = build(tmp_path, kids, extra_deps={"categories": cats})
    card = c.get("/api/f/kids/card", headers=KID).json()
    assert card["title"].startswith("This looks like a scam") and len(card["lines"]) >= 3
    c.post("/api/f/kids/profile", json={"child": True, "label": "Ellie", "purchase_limit": 10}, headers=KID)
    c.post("/api/f/kids/purchase", json={"app": "Roblox", "amount": 2}, headers=KID)
    c.post("/api/f/kids/purchase", json={"app": "Roblox", "amount": 20}, headers=KID)
    cats.count("gaming_scams")
    s = kids.summary(store, "home", categories=cats)
    assert s["kids"] == [{"device": "kids-phone", "label": "Ellie", "purchase_limit": 10.0,
                          "week": {"blocked_gaming": 1, "purchases": 2, "alerts": 1}}]
    assert kids.summary(store, "home")["kids"][0]["week"]["blocked_gaming"] == 0          # no category store: counts 0
