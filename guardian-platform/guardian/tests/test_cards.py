"""Part 4 cards: the adapter boundary, the signed authorization webhook, controls, the sandbox simulator."""
import asyncio
import json
import secrets
import time

import pytest
from features_harness import DAD, DEV, KID, build
from purchases_fake import FakePurchases

from guardian.guardian_features import agents, cards, common
from guardian.guardian_features.store import Store

ENV = {"CARD_PARTNER_KEYS": "wallet1:card-secret-1,wallet2:card-secret-2", "CARD_ADAPTER": "sandbox"}


def signed(body: dict, secret="card-secret-1", kid="wallet1", ts=None, nonce=None):
    raw = json.dumps(body).encode()
    ts = int(time.time()) if ts is None else ts
    nonce = nonce or secrets.token_hex(12)
    return raw, {"content-type": "application/json", "X-Guardian-Key-Id": kid, "X-Guardian-Timestamp": str(ts),
                 "X-Guardian-Nonce": nonce, "X-Guardian-Signature": common.hmac_sign(secret, ts, nonce, raw)}


def setup(tmp_path, env=ENV, fake=None, **extra):
    fake = fake if fake is not None else FakePurchases()
    c, admin, store, sent, deps, _ = build(tmp_path, cards, agents,
                                           extra_deps={"card_env": env, "purchases_mod": fake, **extra})
    card = c.post("/api/f/cards", json={"label": "Groceries card"}, headers=DEV).json()
    return c, admin, store, deps, fake, card


def auth(c, card, amount, name="Kroger", mcc="5411", txn=None, **kw):
    raw, h = signed({"card_id": card["id"], "amount": amount, "currency": "USD",
                     "merchant": {"name": name, "mcc": mcc, "country": "US"}, "txn_id": txn or secrets.token_hex(6)}, **kw)
    return c.post("/api/f/cards/authorize", content=raw, headers=h)


def test_sandbox_card_shape_and_listing(tmp_path):
    c, admin, store, deps, fake, card = setup(tmp_path)
    assert card["id"].startswith("card_") and card["network"] == "sandbox" and len(card["last4"]) == 4 and card["last4"].isdigit()
    assert card["status"] == "active" and card["locked"] is False and card["member"] == "moms-phone" and "no real card number" in card["note"]
    assert c.post("/api/f/cards", json={"label": ""}, headers=DEV).status_code == 400
    assert c.post("/api/f/cards", json={"label": "x"}).status_code == 401
    lst = c.get("/api/f/cards", headers=DEV).json()
    assert lst["adapter"] == "sandbox" and lst["sandbox"] and lst["partner_configured"] and [x["id"] for x in lst["cards"]] == [card["id"]]
    assert c.get("/api/f/cards", headers=DAD).json()["cards"] == []                    # not dad's card
    assert admin.get("/api/f/cards").json()["cards"][0]["id"] == card["id"]
    cols = {r["name"] for r in store.q("PRAGMA table_info(cards)")}
    assert not cols & {"pan", "number", "card_number", "cvv"}                            # no card number anywhere


def test_signature_window_nonce(tmp_path):
    c, admin, store, deps, fake, card = setup(tmp_path)
    assert auth(c, card, 5).status_code == 200
    assert auth(c, card, 5, secret="wrong").status_code == 401
    assert auth(c, card, 5, kid="nobody").status_code == 401
    assert auth(c, card, 5, ts=int(time.time()) - 6 * 60).status_code == 401
    assert auth(c, card, 5, ts=int(time.time()) - 4 * 60).status_code == 200
    assert auth(c, card, 5, nonce="short").status_code == 401
    assert auth(c, card, 5, secret="card-secret-2", kid="wallet2").status_code == 200
    raw, h = signed({"card_id": card["id"], "amount": 5, "merchant": {"name": "Kroger"}, "txn_id": "t-replay"})
    assert c.post("/api/f/cards/authorize", content=raw, headers=h).status_code == 200
    r = c.post("/api/f/cards/authorize", content=raw, headers=h)
    assert r.status_code == 401 and "already seen" in r.json()["detail"]
    raw, h = signed({"card_id": card["id"], "amount": 5, "merchant": {"name": "Kroger"}, "txn_id": "t2"})
    assert c.post("/api/f/cards/authorize", content=raw.replace(b"5,", b"500,"), headers=h).status_code == 401  # tampered
    assert store.q("SELECT COUNT(*) n FROM card_nonces")[0]["n"] >= 4
    assert not store.q("SELECT 1 FROM card_auths WHERE amount=500")


def test_unconfigured_partner_is_503_but_simulator_works(tmp_path):
    c, admin, store, deps, fake, card = setup(tmp_path, env={})
    r = auth(c, card, 5)
    assert r.status_code == 503 and "not switched on" in r.json()["detail"]
    s = c.post(f"/api/f/cards/{card['id']}/simulate", json={"merchant": {"name": "Kroger", "mcc": "5411"}, "amount": 5}, headers=DEV)
    assert s.status_code == 200 and s.json()["approved"] is True and s.json()["simulated"] is True
    assert c.get("/api/f/cards", headers=DEV).json()["partner_configured"] is False


def test_auto_approve_and_response_shape(tmp_path):
    c, admin, store, deps, fake, card = setup(tmp_path)
    d = auth(c, card, 12.5).json()
    assert d["approved"] is True and d["decision"] == "approved" and d["level"] == "auto" and d["request_id"].startswith("pr_")
    assert {"approved", "decision", "level", "reason", "request_id"} <= set(d) and d["simulated"] is False
    req = fake.calls[-1]
    assert req["channel"] == "card" and req["actor"] == {"kind": "card", "id": card["id"], "name": "Groceries card"}
    assert req["member"] == "moms-phone" and req["merchant"] == {"name": "Kroger", "mcc": "5411", "country": "US"}
    row = store.q("SELECT * FROM card_auths")[0]
    assert row["approved"] == 1 and row["key_id"] == "wallet1" and row["merchant"] == "Kroger" and row["ms"] < 500


def test_l2_l3_decline_pending_then_retry_matches_token(tmp_path):
    c, admin, store, deps, fake, card = setup(tmp_path)
    d = auth(c, card, 60, name="Best Buy", mcc="5732").json()
    assert d["approved"] is False and d["decision"] == "declined" and d["level"] == "confirm" and d["pending"] is True
    assert "approve it on your phone and try again" in d["reason"].lower()
    rid = d["request_id"]
    assert store.q("SELECT request_id FROM card_pending")[0]["request_id"] == rid
    # retry before the approval: still waiting, and no second request is created
    n = len(fake.calls)
    d2 = auth(c, card, 60, name="Best Buy", mcc="5732").json()
    assert d2["approved"] is False and d2["pending"] is True and "still waiting" in d2["reason"].lower() and len(fake.calls) == n
    # the member approves on the phone -> the retry matches the live approval token, no fresh evaluation
    fake.decide(rid, True)
    d3 = auth(c, card, 60, name="BEST BUY #123", mcc="5732").json()
    assert d3["approved"] is True and d3["request_id"] == rid and "approved this" in d3["reason"] and len(fake.calls) == n
    tok = fake.requests[rid]["approval_token"]
    assert fake.tokens[tok]["used"] is True                                            # consumed via purchases.verify
    # single use: the same charge again is a fresh evaluation (a new pending request)
    d4 = auth(c, card, 60, name="Best Buy", mcc="5732").json()
    assert d4["approved"] is False and d4["request_id"] != rid and len(fake.calls) == n + 1
    # a different amount does not match an approval
    fake.decide(d4["request_id"], True)
    d5 = auth(c, card, 75, name="Best Buy", mcc="5732").json()
    assert d5["request_id"] != d4["request_id"] and len(fake.calls) == n + 2
    # family level (L3) wording, and a family "no" is a decline without a new request
    d6 = auth(c, card, 400, name="Apple Store", mcc="5732").json()
    assert d6["level"] == "family" and d6["pending"] and "family" in d6["reason"].lower()
    fake.decide(d6["request_id"], False)
    d7 = auth(c, card, 400, name="Apple Store", mcc="5732").json()
    assert d7["approved"] is False and "declined in Guardian" in d7["reason"] and len(fake.calls) == n + 3


def test_restaurant_tip_tolerance(tmp_path):
    tips = []

    class Budget:
        @staticmethod
        def record_spend(store, member, category, amount, source="card", ref=None, household=None):
            tips.append((member, amount, source, ref))

    c, admin, store, deps, fake, card = setup(tmp_path, budget_mod=Budget())
    d = auth(c, card, 50, name="Olive Garden", mcc="5812").json()
    fake.decide(d["request_id"], True)
    assert auth(c, card, 59, name="Olive Garden", mcc="5812").json()["approved"] is True   # +18 % tip
    assert tips == [("moms-phone", 9.0, "card", d["request_id"])]                          # the tip reaches the budget
    assert cards.tolerance_pct("5411") == 0 and cards.tolerance_pct("5813") == 0.2
    assert cards.amount_matches(50, 60, "5812") and not cards.amount_matches(50, 61, "5812") and not cards.amount_matches(50, 50.5, "5411")


def test_block_from_rules(tmp_path):
    c, admin, store, deps, fake, card = setup(tmp_path)
    d = auth(c, card, 5, name="badshop").json()
    assert d["approved"] is False and d["level"] == "block" and "pending" not in d
    assert not store.q("SELECT 1 FROM card_pending")


def test_controls_locked_per_txn_mcc_merchants_monthly(tmp_path):
    c, admin, store, deps, fake, card = setup(tmp_path)
    cid = card["id"]
    r = c.post(f"/api/f/cards/{cid}/controls", json={"locked": True}, headers=DEV).json()
    assert r["locked"] is True and c.get("/api/f/cards", headers=DEV).json()["cards"][0]["status"] == "locked"
    d = auth(c, card, 5).json()
    assert d["approved"] is False and "locked" in d["reason"] and d["level"] == "block"
    n = len(fake.calls)
    c.post(f"/api/f/cards/{cid}/controls", json={"locked": False, "per_txn_max": 10}, headers=DEV)
    d = auth(c, card, 15).json()
    assert d["approved"] is False and "per purchase" in d["reason"] and len(fake.calls) == n   # evaluate never ran
    assert auth(c, card, 9).json()["approved"] is True
    c.post(f"/api/f/cards/{cid}/controls", json={"block_mcc": ["7995"]}, headers=DEV)
    assert "kind of shop" in auth(c, card, 5, mcc="7995").json()["reason"]
    c.post(f"/api/f/cards/{cid}/controls", json={"block_mcc": [], "allow_mcc": [5411, "5499"]}, headers=DEV)
    assert auth(c, card, 5, mcc="5411").json()["approved"] is True
    assert "certain kinds" in auth(c, card, 5, mcc="5732").json()["reason"]
    c.post(f"/api/f/cards/{cid}/controls", json={"allow_mcc": [], "allow_merchants": ["Kroger"]}, headers=DEV)
    assert auth(c, card, 5, name="KROGER #44").json()["approved"] is True
    assert "on its list" in auth(c, card, 5, name="Walmart").json()["reason"]
    c.post(f"/api/f/cards/{cid}/controls", json={"allow_merchants": [], "per_txn_max": None, "monthly_max": 30}, headers=DEV)
    ctl = c.get("/api/f/cards", headers=DEV).json()["cards"][0]["controls"]
    assert "per_txn_max" not in ctl and ctl["monthly_max"] == 30
    spent = store.q("SELECT SUM(amount) s FROM card_auths WHERE approved=1")[0]["s"]      # 9 + 5 + 5 = 19
    assert spent == 19
    assert auth(c, card, 5).json()["approved"] is True
    assert auth(c, card, 5).json()["approved"] is True                                    # 29 of 30
    assert "monthly limit" in auth(c, card, 5).json()["reason"]
    # bad input, ownership, caregivers
    assert c.post(f"/api/f/cards/{cid}/controls", json={"per_txn_max": "lots"}, headers=DEV).status_code == 400
    assert c.post(f"/api/f/cards/{cid}/controls", json={"allow_mcc": ["12345"]}, headers=DEV).status_code == 400
    assert c.post(f"/api/f/cards/{cid}/controls", json={"locked": True}, headers=DAD).status_code == 403
    assert c.post("/api/f/cards/card_nope/controls", json={"locked": True}, headers=DEV).status_code == 404
    assert admin.post(f"/api/f/cards/{cid}/controls", json={"locked": True}).json()["locked"] is True


def test_caregiver_cannot_change_controls(tmp_path):
    c, admin, store, deps, fake, card = setup(tmp_path, roles_of=lambda h: {"kids-phone": "caregiver"})
    r = c.post(f"/api/f/cards/{card['id']}/controls", json={"locked": False}, headers=KID)
    assert r.status_code == 403 and "caregiver" in r.json()["detail"].lower()
    assert c.post("/api/f/cards", json={"label": "mine"}, headers=KID).status_code == 403


def test_simulate_full_path(tmp_path):
    c, admin, store, deps, fake, card = setup(tmp_path)
    s = c.post(f"/api/f/cards/{card['id']}/simulate", json={"merchant": {"name": "Target", "mcc": "5310"}, "amount": 45}, headers=DEV)
    d = s.json()
    assert s.status_code == 200 and d["simulated"] is True and d["level"] == "confirm" and d["pending"] and "elapsed_ms" in d
    assert fake.calls[-1]["note"].startswith("simulated")
    assert store.q("SELECT simulated FROM card_auths")[0]["simulated"] == 1
    fake.decide(d["request_id"], True)
    d2 = c.post(f"/api/f/cards/{card['id']}/simulate", json={"merchant": {"name": "Target", "mcc": "5310"}, "amount": 45}, headers=DEV).json()
    assert d2["approved"] is True and d2["simulated"] is True
    hist = c.get(f"/api/f/cards/{card['id']}/authorizations", headers=DEV).json()["authorizations"]
    assert len(hist) == 2 and all(h["simulated"] for h in hist)
    assert c.post(f"/api/f/cards/{card['id']}/simulate", json={"merchant": {"name": "x"}, "amount": 5}, headers=DAD).status_code == 403
    assert c.post(f"/api/f/cards/{card['id']}/simulate", json={"merchant": {"name": "x"}, "amount": -1}, headers=DEV).status_code == 400
    assert c.post(f"/api/f/cards/{card['id']}/simulate", json={"merchant": {}, "amount": 5}, headers=DEV).status_code == 400


def test_txn_retry_idempotent_and_unknown_card(tmp_path):
    c, admin, store, deps, fake, card = setup(tmp_path)
    a = auth(c, card, 12, txn="txn-1").json()
    n = len(fake.calls)
    b = auth(c, card, 12, txn="txn-1").json()                                            # processor retry, new nonce
    assert b["approved"] == a["approved"] and b["request_id"] == a["request_id"] and b["repeat"] and len(fake.calls) == n
    d = auth(c, {"id": "card_unknown"}, 5).json()
    assert d["approved"] is False and "not known" in d["reason"]


def test_answer_budget_never_waits_for_slow_evaluate(tmp_path):
    c, admin, store, deps, fake, card = setup(tmp_path, fake=FakePurchases(delay=2.0))
    t0 = time.monotonic()
    d = auth(c, card, 5).json()
    assert time.monotonic() - t0 < 1.0                                                   # cut off near 450 ms
    assert d["approved"] is False and "in time" in d["reason"]


def test_no_purchases_module_declines_calmly(tmp_path, monkeypatch):
    c, admin, store, sent, deps, _ = build(tmp_path, cards, extra_deps={"card_env": ENV})
    monkeypatch.setattr(agents, "purchases_mod", lambda deps: None)
    card = c.post("/api/f/cards", json={"label": "c"}, headers=DEV).json()
    d = auth(c, card, 5).json()
    assert d["approved"] is False and "not switched on" in d["reason"]


def test_processor_adapter_is_a_documented_stub(tmp_path):
    store = Store(tmp_path / "p.db")
    a = cards.adapter_for(store, {"card_env": {"CARD_ADAPTER": "processor"}})
    assert isinstance(a, cards.ProcessorAdapter) and isinstance(a, cards.IssuerAdapter) and a.name == "processor"
    for coro in (a.authorize({}), a.set_controls("x", {}), a.list_cards(None), a.create_card("home", "m", "l", None)):
        with pytest.raises(NotImplementedError):
            asyncio.run(coro)
    doc = cards.ProcessorAdapter.__doc__.lower()
    for q in ("sponsor bank", "real-time authorization", "controls api", "card display widget", "disputes"):
        assert q in doc
    assert "TODO" in cards.ProcessorAdapter.__doc__
    assert isinstance(cards.adapter_for(store, {"card_env": {}}), cards.SandboxIssuer)
    assert isinstance(cards.adapter_for(store, {"card_env": {"CARD_ADAPTER": "weird"}}), cards.SandboxIssuer)
    with pytest.raises(TypeError):
        cards.IssuerAdapter(store, {})                                                    # abstract


def test_processor_mode_routes_answer_501(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, cards, extra_deps={"card_env": {**ENV, "CARD_ADAPTER": "processor"},
                                                                         "purchases_mod": FakePurchases()})
    r = c.post("/api/f/cards", json={"label": "c"}, headers=DEV)
    assert r.status_code == 501 and "not finished" in r.json()["detail"]
    raw, h = signed({"card_id": "card_x", "amount": 5, "merchant": {"name": "Kroger"}, "txn_id": "t"})
    assert c.post("/api/f/cards/authorize", content=raw, headers=h).status_code == 501


def test_summary(tmp_path):
    c, admin, store, deps, fake, card = setup(tmp_path)
    auth(c, card, 5)
    auth(c, card, 60)
    c.post(f"/api/f/cards/{card['id']}/controls", json={"locked": True}, headers=DEV)
    s = cards.summary(store, "home")
    assert s == {"cards": 1, "locked": 1, "authorizations_week": 2, "declined_week": 1}
