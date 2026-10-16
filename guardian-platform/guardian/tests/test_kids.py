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


# ---------------- #25 message patterns (consent, ids only) ----------------
def test_patterns_need_a_parents_consent_and_keep_no_text(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, kids, extra_deps={"household_devices": lambda h: ["moms-phone", "dads-phone", "kids-phone"]})
    DEV = {"Authorization": "Bearer moms-phone"}
    c.post("/api/f/kids/profile", json={"child": True, "label": "Ellie"}, headers=KID)
    p = c.get("/api/f/kids/patterns", headers=KID).json()
    assert p["consent"] is False and {x["id"] for x in p["patterns"]} == {"move_private", "secrecy", "photo_request", "currency_ask"}
    assert all(x["phrases"] and x["label"] and x["category"] for x in p["patterns"]) and "Never post the message" in p["rule"]
    # no consent: the server refuses the report, so a phone that scans anyway gains nothing
    r = c.post("/api/f/kids/pattern", json={"pattern_ids": ["secrecy"], "app": "Discord"}, headers=KID)
    assert r.status_code == 403 and "not switched on" in r.json()["detail"] and not sent
    # the child cannot consent for themselves; a parent's phone or the family page can
    assert c.post("/api/f/kids/profile", json={"patterns": True}, headers=KID).status_code == 403
    assert c.post("/api/f/kids/profile", json={"patterns": True, "device": "kids-phone"}, headers=KID).status_code == 403
    assert admin.post("/api/f/kids/profile", json={"patterns": True}).status_code == 400
    assert c.post("/api/f/kids/profile", json={"patterns": True, "device": "nobodys-phone"}, headers=DEV).status_code == 404
    ok = c.post("/api/f/kids/profile", json={"patterns": True, "device": "kids-phone"}, headers=DEV).json()
    assert ok["patterns_consent"] is True and "on the phone" in ok["consent_text"] and "deletes everything" in ok["consent_text"]
    prof = store.q("SELECT patterns_consent, patterns_consent_by FROM kid_profiles WHERE device='kids-phone'")[0]
    assert prof["patterns_consent"] == 1 and prof["patterns_consent_by"] == "moms-phone"
    assert c.get("/api/f/kids/patterns", headers=KID).json()["consent"] is True
    assert c.get("/api/f/kids/profile", headers=KID).json()["patterns_consent"] is True
    # a quiet hit: the kid gets the card, the parents get category + app + time, nothing else
    r = c.post("/api/f/kids/pattern", json={"pattern_ids": ["secrecy", "bogus"], "app": "Discord"}, headers=KID).json()
    assert r["categories"] == ["secrecy"] and r["escalate"] is False and r["told_parents"] is True
    assert r["card"]["title"].startswith("Something about that message") and "secret" in r["card"]["lines"][0]
    assert sorted(s[0] for s in sent) == ["dads-phone", "moms-phone"]
    msg = sent[0][2]
    assert sent[0][1] == "kids_pattern" and sent[0][3] is False and "Ellie" in msg and "Discord" in msg and "keep it secret" in msg
    assert "Nothing to do right now" in msg
    sent.clear()
    # loud only for a photo request, or for move-to-private together with secrecy
    assert c.post("/api/f/kids/pattern", json={"pattern_ids": ["move_private"], "app": "Roblox"}, headers=KID).json()["escalate"] is False
    assert c.post("/api/f/kids/pattern", json={"pattern_ids": ["move_private", "secrecy"], "app": "Roblox"}, headers=KID).json()["escalate"] is True
    assert c.post("/api/f/kids/pattern", json={"pattern_ids": ["photo_request"], "app": "Snapchat"}, headers=KID).json()["escalate"] is True
    assert [s[3] for s in sent if s[0] == "moms-phone"] == [False, True, True] and "check in with them" in sent[-1][2]
    assert c.post("/api/f/kids/pattern", json={"pattern_ids": [], "app": "x"}, headers=KID).status_code == 400
    # what is kept: category, app, time. No text anywhere.
    rows = store.q("SELECT categories, app, escalated FROM kid_pattern_hits ORDER BY id")
    assert [tuple(r) for r in rows] == [("secrecy", "Discord", 0), ("move_to_private", "Roblox", 0), ("move_to_private,secrecy", "Roblox", 1), ("photo_request", "Snapchat", 1)]
    cols = {r["name"] for r in store.q("PRAGMA table_info(kid_pattern_hits)")}
    assert not cols & {"text", "message", "sender", "phrase"}
    tile = kids.summary(store, "home")["kids"][0]
    assert tile["patterns"] == {"on": True, "week": 4}
    # withdrawing consent deletes everything kept and stops the phone
    off = admin.post("/api/f/kids/profile", json={"patterns": False, "device": "kids-phone"}).json()
    assert off["patterns_consent"] is False and "deleted" in off["message"]
    assert store.q("SELECT COUNT(*) n FROM kid_pattern_hits")[0]["n"] == 0
    assert c.get("/api/f/kids/patterns", headers=KID).json()["consent"] is False
    assert c.post("/api/f/kids/pattern", json={"pattern_ids": ["secrecy"], "app": "Discord"}, headers=KID).status_code == 403
    assert "patterns" not in kids.summary(store, "home")["kids"][0]


def test_privacy_doc_describes_the_built_patterns():
    from pathlib import Path
    doc = (Path(__file__).resolve().parents[2] / "docs" / "kids-privacy.md").read_text(encoding="utf-8")
    assert "is built" in doc
    for pid in kids.PATTERN_BY_ID:
        assert f"`{pid}`" in doc, pid
    for phrase in ("GET /api/f/kids/patterns", "POST /api/f/kids/pattern", "patterns: true", "30 days", "403", "escalate",
                   "How to turn it off", "consent", "never the matched phrase"):
        assert phrase in doc, phrase


# ---------------- #24 teen cue pack ----------------
def test_teen_cues_apply_only_with_the_teen_tag():
    from guardian.guardian_features.checker import TEEN_CUES, TEXT_SIGNALS, score_text
    assert all(len(s) == 4 and s[3] == "teen" for s in TEEN_CUES) and all(s in TEXT_SIGNALS for s in TEEN_CUES)
    samples = {
        "Hiring immediately! $500/week part-time, no experience needed. Reply to start today": "job_scam",
        "We'll mail you a check. Deposit this check and send back the rest via Zelle, keep $200 for yourself": "job_scam",
        "Great studio apartment, $600 deposit holds it, I'm out of the country so can't show it before you move in": "rental_scam",
        "I'm a crypto mentor, my signals double your money in a week. Message me": "investment_scam",
        "To verify your age please enter a credit card, you won't be charged": "phishing",
        "Get free followers and get verified for free on insta": "account_takeover",
    }
    for text, cat in samples.items():
        off = score_text(text)
        on = score_text(text, tags={"teen"})
        assert on["score"] > off["score"], text
        assert on["category"] == cat or on["score"] >= 40, (text, on)
    assert score_text("Mystery shopper wanted", tags={"teen"})["reasons"] == ["Job offer that is too easy or wants you to pay first"]
    assert score_text("Mystery shopper wanted")["score"] == 0                                 # an adult's phone is untouched
    assert score_text("can you grab milk on the way home", tags={"teen"})["score"] == 0


def test_cue_tags_teen_tile_and_kids_check_route(tmp_path):
    from guardian.guardian_features import assurance
    c, admin, store, sent, deps, _ = build(tmp_path, kids, assurance)
    DEV = {"Authorization": "Bearer moms-phone"}
    assert kids.cue_tags(store, deps, "home", "dads-phone") == set()
    c.post("/api/f/kids/profile", json={"child": True, "label": "Ellie"}, headers=KID)
    assert kids.cue_tags(store, deps, "home", "kids-phone") == {"teen"}                        # a child profile counts
    admin.post("/api/f/members/teens-phone/profile", json={"type": "teen", "label": "Sam"})
    assert kids.cue_tags(store, deps, "home", "teens-phone") == {"teen"}
    TEEN = {"Authorization": "Bearer teens-phone"}
    v = c.post("/api/f/kids/check", json={"content": "Hiring immediately, $500/week part-time, no experience needed"}, headers=TEEN).json()
    assert v["teen_cues"] is True and v["score"] >= 22 and "hard" not in v and v["kind"] == "text"
    assert c.post("/api/f/kids/check", json={"content": "Hiring immediately, $500/week part-time"}, headers=DEV).json()["teen_cues"] is False
    assert c.post("/api/f/kids/check", json={"content": ""}, headers=TEEN).status_code == 400
    c.post("/api/f/kids/check", json={"content": "see you at 6"}, headers=TEEN)
    s = kids.summary(store, "home")
    assert s["teens"] == [{"device": "teens-phone", "label": "Sam", "week": {"flagged": 1, "checks": 2}}]   # the job text was flagged
    store.log_check("teens-phone", "check", {"score": 75, "level": "scam_likely", "category": "job_scam"})
    assert kids.summary(store, "home")["teens"][0]["week"] == {"flagged": 2, "checks": 3}
    assert [t["device"] for t in s["kids"]] == ["kids-phone"]                                   # the child tile is separate
