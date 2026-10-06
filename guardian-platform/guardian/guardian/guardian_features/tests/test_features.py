import asyncio
import json
import time

from conftest import ADMIN, DEV, FakeAI
from guardian.guardian_features import payment_pause, safeword
from guardian.guardian_features.ai import merge, parse_verdict
from guardian.guardian_features.checker import detect_kind, score_email_address, score_text
from guardian.guardian_features.habits import Habits
from guardian.guardian_features.marketplace import score_listing
from guardian.guardian_features.store import Store

DAY = 86400


# ---------------- checker ----------------
def test_detect_kind():
    assert detect_kind("bob@paypal-support.com") == "email"
    assert detect_kind("(876) 555-0199") == "phone"
    assert detect_kind("usps-redeliver.top/track") == "url"
    assert detect_kind("Your package is held, tap here") == "text"


def test_toll_smishing_text_scores_high():
    v = score_text("FINAL NOTICE: You have an unpaid toll of $4.15. Pay within 24 hours to avoid legal action: ezpass-pay.top")
    assert v["score"] >= 70 and v["category"] == "toll_smishing"


def test_ordinary_text_is_low():
    assert score_text("Hey are we still on for dinner Sunday? I'll bring the pie")["score"] == 0


def test_code_request_is_hard_evidence():
    assert score_text("Send me the code you just got, I need to verify you")["hard"]


def test_email_lookalike():
    assert score_email_address("security@paypal-alerts.com")["score"] >= 60
    assert score_email_address("amazonsupport@gmail.com")["score"] >= 55
    assert score_email_address("receipts@paypal.com")["score"] == 0


def test_check_endpoint_text_with_link_uses_site_check(make_app):
    def site(url):
        return {"score": 90, "action": "block", "category": "phishing", "reasons": ["Fake sign-in page"]}
    c, f, _ = make_app(check_site=site)
    r = c.post("/api/f/check", json={"content": "Your account is locked. Sign in: chase-verify.top/login"}, headers=DEV).json()
    assert r["level"] == "scam_likely"
    assert any("Fake sign-in page" in x for x in r["reasons"])
    assert "hard" not in r


def test_phone_check_uses_reputation(make_app):
    c, _, _ = make_app(lookup_caller=lambda n: {"score": 80, "category": "irs_impersonation"})
    r = c.post("/api/f/check", json={"content": "+1 256 555 0100"}, headers=DEV).json()
    assert r["kind"] == "phone" and r["level"] == "scam_likely"


def test_one_ring_area_code(make_app):
    c, _, _ = make_app()
    assert c.post("/api/f/check", json={"content": "876-555-0199"}, headers=DEV).json()["score"] >= 40


def test_uncertain_check_is_queued_when_ai_offline(make_app):
    c, f, _ = make_app()
    r = c.post("/api/f/check", json={"content": "You've won a $500 gift card! Claim your prize"}, headers=DEV).json()
    assert "deeper_look" in r and f.scanner.pending() == 1


def test_device_auth_required(make_app):
    c, _, _ = make_app()
    assert c.post("/api/f/check", json={"content": "x"}).status_code == 401


# ---------------- AI merge rules ----------------
def test_ai_can_raise():
    assert merge({"score": 30, "reasons": [], "hard": False}, {"score": 85, "category": "x", "reasons": [], "advice": ""})["score"] == 85


def test_ai_lowers_soft_only_a_little():
    assert merge({"score": 60, "reasons": [], "hard": False}, {"score": 5, "category": "x", "reasons": [], "advice": ""})["score"] == 45


def test_ai_cannot_lower_hard_evidence():
    assert merge({"score": 90, "reasons": [], "hard": True}, {"score": 0, "category": "x", "reasons": [], "advice": ""})["score"] == 90


def test_parse_verdict_handles_junk_and_injection():
    assert parse_verdict("no json here") is None
    v = parse_verdict('sure! {"score": 250, "category": "Tech Support!!", "reasons": ["a","b","c","d"]}')
    assert v["score"] == 100 and v["category"] == "techsupport" and len(v["reasons"]) == 3


def test_ai_used_on_uncertain_message(make_app):
    ai = FakeAI(score=88)
    c, _, _ = make_app(ai=ai)
    r = c.post("/api/f/check", json={"content": "Hi is this Linda? I have a great investment opportunity in a new platform"}, headers=DEV).json()
    assert ai.calls == 1 and r["score"] >= 88 and r["ai"]


# ---------------- marketplace ----------------
def test_rental_scam_listing():
    v = score_listing("Beautiful 3 bedroom house for rent. I'm out of the country on missionary work so I'll mail you the keys. "
                      "Send the deposit by Zelle first to hold it. Text me at my number.", price=650, typical=1600)
    assert v["score"] >= 70 and v["category"] == "rental_scam"


def test_google_voice_code_scam_is_hard():
    assert score_listing("Before we meet send me the 6 digit code Google sent to verify you're real")["hard"]


def test_marketplace_endpoint(make_app):
    c, _, _ = make_app()
    r = c.post("/api/f/marketplace", json={"text": "Couch, pick up in person, cash only", "price": 200, "typical": 250}, headers=DEV).json()
    assert r["level"] == "looks_ok"


# ---------------- payment pause ----------------
def test_payment_pause_protect_money_always_stops():
    a = payment_pause.assess({"protect_money": True}, "zelle", "1000_4999")
    assert a["decision"] == "stop" and a["notify_contact"]


def test_payment_pause_gift_card_under_pressure_stops():
    assert payment_pause.assess({"rushed": True}, "gift_card", "100_999")["decision"] == "stop"


def test_payment_pause_ordinary_goes():
    assert payment_pause.assess({}, "card", "under_100")["decision"] == "go"


def test_payment_stop_notifies_contact(make_app):
    c, _, sent = make_app()
    r = c.post("/api/f/pay/assess", json={"answers": {"secret": True, "on_phone_now": True}, "method": "wire", "amount": "5000_plus"}, headers=DEV).json()
    assert r["decision"] == "stop" and sent and sent[-1][3] is True


# ---------------- safe word ----------------
def test_safeword_roundtrip_and_hash_only(tmp_path):
    s = Store(tmp_path / "a.db")
    assert not safeword.set_word(s, "home", "abc")["ok"]
    assert safeword.set_word(s, "home", "Purple Tractor")["ok"]
    row = s.q("SELECT hash FROM safewords")[0]
    assert b"purple" not in bytes(row["hash"])
    assert safeword.verify(s, "home", "  purple   tractor ")["match"]
    assert not safeword.verify(s, "home", "green tractor")["match"]


def test_safeword_lockout(tmp_path):
    s = Store(tmp_path / "b.db")
    safeword.set_word(s, "home", "purple tractor")
    for _ in range(5):
        safeword.verify(s, "home", "wrong guess")
    r = safeword.verify(s, "home", "purple tractor")
    assert r["locked"] and not r["match"]


def test_safeword_mismatch_alerts_family(make_app):
    c, _, sent = make_app()
    c.post("/api/f/safeword", json={"word": "purple tractor"}, headers=ADMIN)
    r = c.post("/api/f/safeword/verify", json={"word": "blue tractor"}, headers=DEV).json()
    assert not r["match"] and sent[-1][1] == "family_emergency"


# ---------------- habits / anomalies ----------------
def _seed_routine(h, dev, start, days=10):
    # daytime person: active 9am-8pm Central, opens banking app once most days
    for d in range(days):
        base = start + d * DAY
        for hr in range(9, 20):
            h.record(dev, "activity", base + (hr + 6) * 3600)
        if d % 2 == 0:
            h.record(dev, "payment", base + (14 + 6) * 3600)


def test_scam_sequence_detected_from_day_one(tmp_path):
    h = Habits(Store(tmp_path / "h.db"))
    t = 1_780_000_000
    h.record("p", "call_unknown", t)
    a = h.record("p", "gift_card", t + 600)
    assert a and "sequence" in a["signals"] and "unknown number" in a["reasons"][0]


def test_flagged_call_then_remote_access_scores_higher(tmp_path):
    h = Habits(Store(tmp_path / "h.db"))
    t = 1_780_000_000
    h.record("p", "call_flagged", t)
    a = h.record("p", "remote_access", t + 300)
    assert a["score"] >= 60


def test_no_sequence_after_window(tmp_path):
    h = Habits(Store(tmp_path / "h.db"))
    t = 1_780_000_000
    h.record("p", "call_unknown", t)
    assert h.record("p", "payment", t + 3 * 3600) is None


def test_odd_hour_plus_first_ever_after_warmup(tmp_path):
    s = Store(tmp_path / "h.db")
    h = Habits(s)
    start = 1_780_000_000 - (1_780_000_000 % DAY)
    _seed_routine(h, "p", start)
    three_am = start + 10 * DAY + (3 + 6) * 3600
    a = h.record("p", "crypto", three_am)
    assert a and {"first_ever", "odd_hour"} <= set(a["signals"])


def test_normal_routine_raises_nothing(tmp_path):
    s = Store(tmp_path / "h.db")
    h = Habits(s)
    start = 1_780_000_000 - (1_780_000_000 % DAY)
    _seed_routine(h, "p", start)
    assert h.record("p", "payment", start + 10 * DAY + (14 + 6) * 3600) is None
    assert not h.recent_anomalies("p", days=3650)


def test_alerts_are_deduplicated(tmp_path):
    h = Habits(Store(tmp_path / "h.db"))
    t = 1_780_000_000
    h.record("p", "call_unknown", t)
    assert h.record("p", "wire", t + 60)
    assert h.record("p", "wire", t + 120) is None


def test_bank_app_after_unknown_call_alone_is_not_alarming(tmp_path):
    h = Habits(Store(tmp_path / "h.db"))
    t = 1_780_000_000
    h.record("p", "call_unknown", t)
    assert h.record("p", "payment", t + 60) is None


def test_habits_store_no_specifics(tmp_path):
    s = Store(tmp_path / "h.db")
    Habits(s).record("p", "payment", 1_780_000_000)
    cols = {r["name"] for r in s.q("PRAGMA table_info(habit_counts)")} | {r["name"] for r in s.q("PRAGMA table_info(recent_events)")}
    assert cols == {"device", "kind", "hour_ts", "n", "ts"}


def test_events_endpoint_notifies(make_app):
    c, _, sent = make_app()
    now = int(time.time())
    r = c.post("/api/f/events", json={"events": [{"kind": "call_unknown", "ts": now}, {"kind": "wire", "ts": now + 100},
                                                 {"kind": "bogus"}]}, headers=DEV).json()
    assert len(r["anomalies"]) == 1 and sent[-1][1] == "unusual_activity"


def test_profile_reports_usual_hours(tmp_path):
    h = Habits(Store(tmp_path / "h.db"))
    start = int(time.time()) - 12 * DAY
    start -= start % DAY
    _seed_routine(h, "p", start)
    p = h.profile("p")
    assert not p["learning"] and p["usual_hours"]


# ---------------- recovery ----------------
def test_recovery_merges_and_orders(make_app):
    c, _, sent = make_app()
    r = c.post("/api/f/recovery", json={"picks": ["remote_access", "paid_gift_card"]}, headers=DEV).json()
    ids = [s["id"] for s in r["steps"]]
    assert ids[0] in ("disconnect_device", "call_bank") and "gift_card_issuer" in ids and "watch_recovery_scams" in ids
    assert len(ids) == len(set(ids)) and sent[-1][1] == "recovery"
    r2 = c.post("/api/f/recovery/step", json={"plan": r["plan"], "step": ids[0]}, headers=DEV).json()
    assert r2["remaining"] == r["remaining"] - 1


# ---------------- brief ----------------
def test_brief_k_anonymity_and_template(make_app):
    c, f, _ = make_app()
    for i in range(4):
        f.store.touch_device(f"d{i}", region="Huntsville, AL")
        f.store.log_check(f"d{i}", "check", {"score": 80, "level": "scam_likely", "category": "toll_smishing"})
    c.post("/api/f/region", json={"region": "Huntsville, AL"}, headers=DEV)
    body = c.get("/api/f/brief", headers=DEV).json()["body"]
    assert "toll" not in body.lower()  # only 4 devices: below K, must not appear
    f.store.touch_device("d5", region="Huntsville, AL")
    f.store.log_check("d5", "check", {"score": 80, "level": "scam_likely", "category": "toll_smishing"})
    body = c.post("/api/f/brief/refresh", json={"region": "Huntsville, AL"}, headers=ADMIN).json()["body"]
    assert "toll" in body.lower()


# ---------------- scanner ----------------
def test_scanner_escalates_and_deletes_payload(make_app):
    ai = FakeAI(score=None)
    c, f, sent = make_app(ai=ai)
    f.scanner.enqueue("moms-phone", "check", "some uncertain message", 40)
    ai.score = 92
    out = asyncio.run(f.scanner.drain())
    assert out[0]["escalated"] and sent[-1][3] is True
    assert f.store.q("SELECT payload FROM scan_queue")[0]["payload"] is None


def test_scanner_waits_when_ai_offline(make_app):
    c, f, _ = make_app()
    f.scanner.enqueue("moms-phone", "check", "x", 40)
    assert asyncio.run(f.scanner.drain()) == [] and f.scanner.pending() == 1


def test_anomaly_explanations(make_app):
    ai = FakeAI(score=50)
    c, f, _ = make_app(ai=ai)
    now = int(time.time())
    c.post("/api/f/events", json={"events": [{"kind": "call_unknown", "ts": now}, {"kind": "gift_card", "ts": now + 60}]}, headers=DEV)
    asyncio.run(f.scanner.explain_anomalies())
    assert c.get("/api/f/anomalies", headers=ADMIN).json()["anomalies"][0]["explained"] == "AI wrote this."


# ---------------- family dashboard ----------------
def test_family_summary_and_page(make_app):
    c, f, _ = make_app()
    c.post("/api/f/region", json={"region": "Huntsville, AL", "label": "Mom's phone"}, headers=DEV)
    c.post("/api/f/pay/assess", json={"answers": {"protect_money": True}, "method": "zelle", "amount": "1000_4999"}, headers=DEV)
    s = c.get("/api/f/family", headers=ADMIN).json()
    m = s["members"][0]
    assert m["label"] == "Mom's phone" and m["status"] == "attention" and m["payment_stops"] == 1
    assert c.get("/api/f/family").status_code == 401
    assert "Your family's protection" in c.get("/family", headers=ADMIN).text


def test_breach_watch_without_key(make_app):
    c, _, _ = make_app()
    r = c.post("/api/f/breach/watch", json={"email": "mom@example.com"}, headers=DEV).json()
    assert r["watching"] and r["available"] is False


# ---------------- DNS hook ----------------
def test_categorize_suffix_match():
    from guardian.guardian_features.dns_hook import categorize
    assert categorize("download.anydesk.com.") == "remote_access"
    assert categorize("www.westernunion.com") == "wire"
    assert categorize("notanydesk.com") is None
    assert categorize("example.org") is None


def test_hook_debounces_and_detects_sequence(tmp_path):
    from guardian.guardian_features.dns_hook import LookupHook
    s = Store(tmp_path / "h.db")
    h = Habits(s)
    hook = LookupHook(h)
    t = 1_780_000_000
    h.record("p", "call_unknown", t)
    for i in range(30):  # one page load = many lookups
        hook.on_lookup("p", "cdn.bitcoindepot.com", {"action": "allow"}, now=t + 60 + i)
    rows = s.q("SELECT n FROM habit_counts WHERE kind='crypto'")
    assert rows[0]["n"] == 1
    assert h.recent_anomalies("p", days=3650)[0]["kind"] == "crypto"


def test_delivery_smish_with_lookalike_link_without_site_check(make_app):
    c, _, _ = make_app()
    r = c.post("/api/f/check", json={"content": "USPS: Your package is on hold due to an incomplete address. "
               "Update within 24 hours: usps-redeliver.top"}, headers=DEV).json()
    assert r["level"] == "scam_likely" and any("USPS" in x for x in r["reasons"])


def test_real_brand_link_not_flagged():
    from guardian.guardian_features.checker import score_link_host
    assert score_link_host("https://tools.usps.com/go/TrackConfirmAction")["score"] == 0
