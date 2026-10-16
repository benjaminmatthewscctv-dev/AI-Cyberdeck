"""Area 6: letters, bills, known payees, the check log and tax season (rules only, AI stubbed)."""
import asyncio
import datetime as dt

from fastapi import APIRouter, FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from guardian.guardian_features import brief, docs
from guardian.guardian_features.ai import merge
from guardian.guardian_features.checker import Checker
from guardian.guardian_features.store import Store

DEV = {"Authorization": "Bearer moms-phone"}

IRS_SCAM = ("INTERNAL REVENUE SERVICE — FINAL NOTICE. Our records show you owe $4,312.00 in back taxes. "
            "Call 1-888-555-0142 within 24 hours to avoid arrest and a warrant. We accept payment by gift card.")
IRS_REAL = ("Department of the Treasury, Internal Revenue Service. Notice CP14. You have an unpaid balance of $312.00. "
            "Pay online at www.irs.gov/payments or call 800-829-1040. You have 21 days to respond.")
SSA_SCAM = "Social Security Administration: your Social Security number has been suspended due to suspicious activity. Call now."
MEDICARE_SCAM = "Medicare: a $25 processing fee is required for your new Medicare card. Provide your Medicare number to verify."
WATER_BILL = "City of Huntsville Water. Your water bill of $42.10 is due March 3. Pay online at hsvutil.org or mail a check."
SERVICER = ("Important: the servicing of your mortgage loan has been transferred. Payments must now be sent to our new "
            "account. Call 1-877-555-0199 today.")


class QuietAI:
    """A node that is 'up' but gives no opinion, so rules decide."""
    configured = True

    def __init__(self, online=False, score=None):
        self.online, self.score = online, score

    def available(self):
        return self.online

    async def judge(self, task, content, max_chars=6000):
        if self.score is None:
            return None
        return {"score": self.score, "category": "ai_flagged", "reasons": ["AI saw a pattern"], "advice": "AI advice"}


def make_app(tmp_path, ai=None):
    app, r, sent = FastAPI(), APIRouter(), []

    def device_auth(authorization: str = Header(default="")):
        if not authorization.startswith("Bearer "):
            raise HTTPException(401)
        return authorization[7:]

    async def notify(device, category, message, escalate=False):
        sent.append((device, category, message, escalate))

    ai = ai or QuietAI()
    store = Store(tmp_path / "f.db")
    deps = {"store": store, "ai": ai, "checker": Checker(ai), "habits": None, "breach": None, "notify": notify,
            "device_auth": device_auth, "require_auth": lambda: None, "household_of": lambda d: "home",
            "check_site": None}
    docs.mount(r, deps)
    app.include_router(r)
    return TestClient(app), store, sent


# ---------------- the rules ----------------
def test_wrong_agency_number_is_hard_evidence():
    v = docs.score(IRS_SCAM)
    assert v["hard"] and v["score"] == 100 and v["level"] == "scam_likely" and v["agency"] == "irs"
    assert any("800-829-1040" in x for x in v["reasons"])
    assert "800-829-1040" in v["advice"] and "never calls" in v["what_real_agency_does"]
    assert v["category"] == "agency_impersonation"


def test_real_irs_notice_with_the_real_number_stays_calm():
    v = docs.score(IRS_REAL)
    assert not v["hard"] and v["level"] != "scam_likely" and v["agency"] == "irs"
    assert not any("real number" in x for x in v["reasons"])


def test_gift_card_crypto_or_wire_is_always_hard():
    assert docs.score("Pay the invoice balance with Bitcoin at the kiosk on Main St.")["hard"]
    assert docs.score("Remit by wire transfer to the account below.")["hard"]
    assert docs.score("Your water bill is due. Pay by check or on our website.")["hard"] is False
    # the vision reader may spot a payment method the text regex missed
    v = docs.score("Your bill is ready.", {"payment_methods": ["gift card"]})
    assert v["hard"] and v["score"] == 100


def test_agency_facts_have_the_real_numbers():
    assert docs.AGENCY_FACTS["irs"]["phones"] == ["800-829-1040"]
    assert docs.AGENCY_FACTS["ssa"]["phones"] == ["800-772-1213"]
    assert docs.AGENCY_FACTS["medicare"]["phones"] == ["800-633-4227"]
    for key in ("dmv", "mortgage_servicer", "utility", "toll", "invoice"):
        f = docs.AGENCY_FACTS[key]
        assert f["contact"] and f["never"] and f["real_number_hint"], key


def test_ssa_suspension_and_medicare_card_fee():
    v = docs.score(SSA_SCAM)
    assert v["hard"] and v["agency"] == "ssa" and "800-772-1213" in v["advice"]
    v = docs.score(MEDICARE_SCAM)
    assert v["agency"] == "medicare" and v["score"] >= 40 and "800-633-4227" in v["what_real_agency_does"] + v["advice"]


def test_ordinary_bill_is_fine_and_servicer_change_asks_for_a_call():
    v = docs.score(WATER_BILL)
    assert v["level"] == "looks_ok" and v["agency"] == "utility" and not v["reasons"]
    v = docs.score(SERVICER, kind="servicer_change")
    assert v["level"] in ("caution", "scam_likely") and v["category"] == "servicer_change_fraud"
    assert "old" in v["advice"].lower() or "statement" in v["advice"].lower()


def test_throwaway_link_in_a_government_letter_counts():
    v = docs.score("Social Security benefit update. Review your statement at ssa-benefits-review.top within 48 hours.")
    assert any("unusual web address" in x or ".gov" in x for x in v["reasons"]) and v["score"] >= 40


def test_ai_may_raise_but_never_lower_a_hard_verdict():
    hard = docs.score(IRS_SCAM)
    assert merge(hard, {"score": 5, "category": "safe", "reasons": [], "advice": ""})["score"] == 100
    soft = docs.score(SERVICER, kind="servicer_change")
    assert merge(soft, {"score": 95, "category": "servicer_fraud", "reasons": ["x"], "advice": ""})["score"] == 95
    out = asyncio.run(docs.with_ai(QuietAI(online=True, score=90), docs.score(SERVICER, kind="servicer_change"), SERVICER))
    assert out["score"] == 90 and out["level"] == "scam_likely" and out["ai"]
    out = asyncio.run(docs.with_ai(QuietAI(online=False), docs.score(WATER_BILL), WATER_BILL))
    assert out["ai"] is False


# ---------------- tax season ----------------
def test_season_is_january_to_april():
    for m in (1, 2, 3, 4):
        s = docs.season(dt.date(2027, m, 15))
        assert s["tax_season"] and s["lead"] and any("IP PIN" in x or "Identity Protection PIN" in x for x in s["checklist"])
        assert any("early" in x for x in s["checklist"])
    for m in (5, 10, 12):
        s = docs.season(dt.date(2027, m, 15))
        assert not s["tax_season"] and s["lead"] is None and s["checklist"]
    assert docs.season(dt.datetime(2027, 2, 1, 9, 0))["tax_season"] and docs.season(dt.datetime(2027, 2, 1).timestamp())["tax_season"]


def test_brief_leads_with_tax_scams_in_season():
    body = brief.template("Huntsville, AL", [], [], lead=docs.TAX_LEAD)
    assert body.startswith("It's tax season") and "Quiet week" in body
    body = brief.template("Huntsville, AL", [{"category": "toll_smishing", "label": "fake unpaid-toll texts", "count": 9}],
                          [], lead=docs.TAX_LEAD)
    assert body.splitlines()[0].startswith("It's tax season") and "toll" in body
    assert "tax season" not in brief.template("Huntsville, AL", [], []).lower()


# ---------------- payees ----------------
def test_payee_crud_and_verify(tmp_path):
    c, store, _ = make_app(tmp_path)
    assert c.get("/api/f/payees", headers=DEV).json() == {"payees": []}
    p = c.post("/api/f/payees", headers=DEV, json={"name": "Huntsville Utilities", "phone": "(256) 535-1200",
                                                   "account_last4": "xx-4471", "note": "water + power"}).json()["payee"]
    assert p["account_last4"] == "4471" and p["id"]
    assert c.post("/api/f/payees", headers=DEV, json={"name": "  "}).status_code == 400
    assert [x["name"] for x in c.get("/api/f/payees", headers=DEV).json()["payees"]] == ["Huntsville Utilities"]

    same = c.post("/api/f/docs/verify_payee", headers=DEV,
                  json={"name": "huntsville utilities", "phone": "256-535-1200", "account_last4": "4471"}).json()
    assert same["known"] and same["changed"] == [] and "match" in same["advice"]
    moved = c.post("/api/f/docs/verify_payee", headers=DEV, json={"name": "Huntsville Utilities", "phone": "888-555-0100"}).json()
    assert moved["known"] and moved["changed"] == ["phone"]
    assert "Call the number you already have on file: (256) 535-1200" in moved["advice"]
    acct = c.post("/api/f/docs/verify_payee", headers=DEV, json={"name": "Huntsville Utilities", "account_last4": "9999"}).json()
    assert acct["changed"] == ["account_last4"] and "before sending any payment" in acct["advice"]
    new = c.post("/api/f/docs/verify_payee", headers=DEV, json={"name": "Acme Roofing"}).json()
    assert new["known"] is False and "isn't on your list" in new["advice"]

    assert c.delete(f"/api/f/payees/{p['id']}", headers=DEV).json()["ok"]
    assert c.delete(f"/api/f/payees/{p['id']}", headers=DEV).status_code == 404
    assert c.get("/api/f/payees", headers=DEV).json()["payees"] == []
    assert c.get("/api/f/payees").status_code == 401


def test_payees_are_per_household(tmp_path):
    store = Store(tmp_path / "h.db")
    store.ensure(docs.SCHEMA)
    docs.add_payee(store, "home", "Plumber Pete", "256-555-0101")
    assert docs.verify_payee(store, "other", "Plumber Pete")["known"] is False
    assert docs.verify_payee(store, "home", "Pete")["known"] is True


# ---------------- check log ----------------
def test_check_log_cleared_mismatch_notifies_family(tmp_path):
    c, store, sent = make_app(tmp_path)
    r = c.post("/api/f/checks", headers=DEV, json={"payee": "Dr. Patel", "amount": "120.00", "date": "2026-10-14"}).json()
    assert r["ok"] and "gel pen" in r["reminder"]
    cid = r["check"]["id"]
    lst = c.get("/api/f/checks", headers=DEV).json()
    assert "gel pen" in lst["reminder"] and "post office" in lst["reminder"]
    assert lst["checks"][0]["open"] and lst["checks"][0]["cleared_amount"] is None and lst["checks"][0]["mismatch"] is False
    assert c.post("/api/f/checks", headers=DEV, json={"payee": "x", "amount": "lots"}).status_code == 400
    assert c.post("/api/f/checks", headers=DEV, json={"payee": "", "amount": 5}).status_code == 400

    ok = c.post(f"/api/f/checks/{cid}/cleared", headers=DEV, json={"amount": 120}).json()
    assert ok["mismatch"] is False and sent == [] and not ok["open"]
    cid2 = c.post("/api/f/checks", headers=DEV, json={"payee": "Dr. Patel", "amount": 120}).json()["check"]["id"]
    bad = c.post(f"/api/f/checks/{cid2}/cleared", headers=DEV, json={"amount": 1200}).json()
    assert bad["mismatch"] and "$120.00" in bad["message"] and "$1,200.00" in bad["message"]
    assert sent and sent[-1][1] == "check_fraud" and sent[-1][3] is True
    assert c.get("/api/f/checks", headers=DEV).json()["checks"][0]["mismatch"] is True
    assert c.post("/api/f/checks/999/cleared", headers=DEV, json={"amount": 1}).status_code == 404
    assert c.post(f"/api/f/checks/{cid}/cleared", headers=DEV, json={}).status_code == 400


# ---------------- endpoints + summary ----------------
def test_docs_check_endpoint_and_season(tmp_path):
    c, store, _ = make_app(tmp_path)
    v = c.post("/api/f/docs/check", headers=DEV, json={"text": IRS_SCAM}).json()
    assert v["level"] == "scam_likely" and v["agency"] == "irs" and "hard" not in v and v["kind"] == "letter"
    assert v["what_real_agency_does"] and v["advice"].startswith("Don't pay")
    assert store.q("SELECT feature FROM checks")[0]["feature"] == "docs"
    assert c.post("/api/f/docs/check", headers=DEV, json={"text": ""}).status_code == 400
    v = c.post("/api/f/docs/check", headers=DEV, json={"text": SERVICER, "kind": "servicer_change"}).json()
    assert v["kind"] == "servicer_change" and v["category"] == "servicer_change_fraud"
    s = c.get("/api/f/docs/season", headers=DEV).json()
    assert set(s) >= {"tax_season", "checklist"} and isinstance(s["checklist"], list)


def test_summary_counts(tmp_path):
    c, store, _ = make_app(tmp_path)
    c.post("/api/f/payees", headers=DEV, json={"name": "A"})
    c.post("/api/f/payees", headers=DEV, json={"name": "B"})
    cid = c.post("/api/f/checks", headers=DEV, json={"payee": "A", "amount": 10}).json()["check"]["id"]
    c.post("/api/f/checks", headers=DEV, json={"payee": "B", "amount": 20})
    c.post(f"/api/f/checks/{cid}/cleared", headers=DEV, json={"amount": 10})
    s = docs.summary(store, "home")
    assert s["payees"] == 2 and s["checks_open"] == 1 and s["checks_mismatched"] == 0
    assert isinstance(s["tax_season"], bool) and s["checklist"]
    assert docs.summary(store, "elsewhere")["payees"] == 0


# ---------------- #21 closing-wire guard ----------------
def test_closing_wire_change_is_a_hard_stop_with_verify_payee(tmp_path):
    msg = ("Hi, this is Janet from Premier Title. Please note our updated wiring instructions for your closing funds on Friday: "
           "First National, routing 061000104, account 7781123. Wire by noon to keep the closing date.")
    v = docs.score(msg)
    assert v["hard"] and v["score"] == 100 and v["category"] == "closing_wire_fraud" and v["suggest"] == "verify_payee"
    assert v["reasons"][0].startswith("Changed wiring instructions") and "original contract" in v["advice"] and v["advice"].startswith("Stop")
    assert "never changes its wiring instructions" in v["what_real_agency_does"]
    v = docs.score("We have changed our bank. Send the closing funds by wire to the new account below.", kind="servicer_change")
    assert v["hard"] and v["category"] == "closing_wire_fraud" and v["suggest"] == "verify_payee"
    assert docs.closing_wire("The title company will call you about the closing funds next week") is False     # no wire
    assert docs.closing_wire("Wire your down payment to the account below") is True
    ok = docs.score("Premier Title: your closing is Friday at 10am. Bring a photo ID. Call us at 256-555-0150 with questions.")
    assert not ok["hard"] and ok["category"] != "closing_wire_fraud" and "suggest" not in ok
    c, store, _ = make_app(tmp_path)
    r = c.post("/api/f/docs/check", headers=DEV, json={"text": msg, "kind": "servicer_change"}).json()
    assert r["level"] == "scam_likely" and r["suggest"] == "verify_payee" and r["category"] == "closing_wire_fraud" and "hard" not in r


# ---------------- #22 EOB ----------------
EOB = ("Medicare Summary Notice. THIS IS NOT A BILL. Claims processed 08/14/2026 - 09/10/2026.\n"
       "Dr. Maria Lopez, office visit 08/21/2026, amount charged $240.00, Medicare approved $118.40.\n"
       "Rocket City Orthopedics, knee brace 09/02/2026, $1,150.00.\n"
       "Valley Imaging, MRI 09/08/2026, $2,300.00. Questions? Call 1-800-MEDICARE (1-800-633-4227).")


def test_eob_review_extracts_lines_and_points_at_the_medicare_card():
    v = docs.score(EOB, kind="eob")
    assert v["category"] == "medical_identity" and not v["hard"] and v["level"] == "looks_ok" and v["agency"] == "medicare"
    e = v["eob"]
    assert "Dr. Maria Lopez" in e["providers"] and "Rocket City Orthopedics" in e["providers"] and "Valley Imaging" in e["providers"]
    assert {"08/21/2026", "09/02/2026", "09/08/2026"} <= set(e["dates"]) and {"$240.00", "$1,150.00", "$2,300.00"} <= set(e["amounts"])
    assert any("equipment" in p for p in e["prompts"]) and any("never heard of" in p for p in e["prompts"])
    assert "800-633-4227" in e["advice"] and "not a number printed on the letter" in e["advice"] and e["looks_like_eob"]
    assert v["advice"] == docs.EOB_ADVICE
    # a private plan's EOB carries the plan's own number: not treated as a fake Medicare letter
    private = "Humana Medicare Advantage Explanation of Benefits. Dr. Chen, 07/01/2026, $95.00. Questions? 1-800-457-4708."
    assert not docs.score(private, kind="eob")["hard"]
    # the real fraud still shows: a gift-card demand on an 'EOB' is hard
    assert docs.score(EOB + "\nPay the balance with a gift card.", kind="eob")["hard"]
    # amounts the vision reader found are merged
    assert "$12.00" in docs.eob_review("x", {"amounts": ["$12.00"]})["amounts"]


def test_eob_kind_is_detected_at_the_endpoint(tmp_path):
    c, store, _ = make_app(tmp_path)
    r = c.post("/api/f/docs/check", headers=DEV, json={"text": EOB}).json()
    assert r["kind"] == "eob" and r["category"] == "medical_identity" and r["eob"]["providers"] and "hard" not in r
    assert c.post("/api/f/docs/check", headers=DEV, json={"text": IRS_SCAM}).json()["kind"] == "letter"


# ---------------- #20 property alert checklist item ----------------
def test_season_carries_the_property_alert_item():
    for m in (2, 9):
        s = docs.season(dt.date(2027, m, 1))
        assert s["items"] == [{"id": "property_alert_enrolled", "text": docs.PROPERTY_ALERT_TEXT, "playbook": "deed_fraud"}]
        assert s["checklist"][-1] == docs.PROPERTY_ALERT_TEXT and "Madison County" in s["checklist"][-1]
