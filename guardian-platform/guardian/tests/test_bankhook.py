"""Part 3 #2: partner-signed pre-transfer decisions, household tokens, replay protection, the OpenAPI document."""
import json
import secrets
import time

from features_harness import DEV, build
from guardian.guardian_features import bankhook, computers, moneywatch, payment_pause
from guardian.guardian_features.store import Store

KEYS = {"BANK_PARTNER_KEYS": "fifththird:test-secret-53,other:second-secret"}


def signed(body: dict, secret="test-secret-53", kid="fifththird", ts=None, nonce=None):
    raw = json.dumps(body).encode()
    ts = int(time.time()) if ts is None else ts
    nonce = nonce or secrets.token_hex(12)
    return raw, {"content-type": "application/json", "X-Guardian-Key-Id": kid, "X-Guardian-Timestamp": str(ts),
                 "X-Guardian-Nonce": nonce, "X-Guardian-Signature": bankhook.sign(secret, ts, nonce, raw)}


def setup(tmp_path, *mods, env=KEYS):
    c, admin, store, sent, deps, _ = build(tmp_path, computers, moneywatch, bankhook, *mods, extra_deps={"bank_env": env})
    tok = c.post("/api/f/bank/link", json={"label": "Fifth Third"}, headers=DEV).json()
    return c, admin, store, sent, tok


def test_partner_keys_parse():
    assert bankhook.partner_keys(KEYS) == {"fifththird": "test-secret-53", "other": "second-secret"}
    assert bankhook.partner_keys({"BANK_PARTNER_KEYS": " , bad, :x, ok:y "}) == {"ok": "y"}
    assert bankhook.partner_keys({}) == {}


def test_link_lifecycle(tmp_path):
    c, admin, store, sent, tok = setup(tmp_path)
    assert tok["household_token"].startswith("gh_") and tok["prefix"] == tok["household_token"][:8] and "shown only now" in tok["note"]
    links = c.get("/api/f/bank/link", headers=DEV).json()
    assert links["linked"] is True and links["configured"] is True
    assert links["links"] == [{**links["links"][0], "prefix": tok["prefix"], "label": "Fifth Third", "revoked": False, "uses": 0}]
    assert {"id", "created", "label"} <= set(links["links"][0])
    assert "household_token" not in links["links"][0]                                    # never shown again
    assert store.q("SELECT token_hash FROM bank_links")[0]["token_hash"] != tok["household_token"]   # hashed at rest
    assert admin.get("/api/f/bank/link").json()["links"][0]["id"] == tok["id"]
    assert admin.delete(f"/api/f/bank/link/{tok['id']}").json()["ok"] and c.delete("/api/f/bank/link/999", headers=DEV).status_code == 404
    after = c.get("/api/f/bank/link", headers=DEV).json()
    assert after["links"][0]["revoked"] is True and after["linked"] is False
    assert c.post("/api/f/bank/link").status_code == 401
    # revoke-all
    t2 = c.post("/api/f/bank/link", headers=DEV).json()
    c.post("/api/f/bank/link", headers=DEV)
    assert c.get("/api/f/bank/link", headers=DEV).json()["linked"] is True
    r = c.delete("/api/f/bank/link", headers=DEV).json()
    assert r == {**r, "ok": True, "revoked": 2, "linked": False}
    assert c.get("/api/f/bank/link", headers=DEV).json()["linked"] is False
    assert bankhook.resolve_token(store, t2["household_token"]) is None


def test_pretransfer_go_slow_stop(tmp_path):
    c, admin, store, sent, tok = setup(tmp_path)
    raw, h = signed({"household_token": tok["household_token"], "amount_bucket": "under_100", "method": "card", "recipient_new": False})
    r = c.post("/api/f/bank/pretransfer", content=raw, headers=h)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["decision"] == "go" and d["armed"] is False and d["cool_off_minutes"] == 0 and set(d) == {"decision", "armed", "reasons", "cool_off_minutes", "message", "score"}
    raw, h = signed({"household_token": tok["household_token"], "amount_bucket": "1000_4999", "method": "wire", "recipient_new": True})
    d = c.post("/api/f/bank/pretransfer", content=raw, headers=h).json()
    assert d["decision"] == "slow_down" and d["cool_off_minutes"] == 30 and "someone new" in " ".join(d["reasons"])
    assert d["score"] == payment_pause.METHOD_RISK["wire"] + payment_pause.AMOUNT_RISK["1000_4999"] + bankhook.NEW_RECIPIENT_BUMP
    assert not sent
    # the same wire with "they contacted me first" tips it over to stop
    raw, h = signed({"household_token": tok["household_token"], "amount_bucket": "1000_4999", "method": "wire", "recipient_new": True,
                     "answers": {"they_contacted": True}})
    assert c.post("/api/f/bank/pretransfer", content=raw, headers=h).json()["decision"] == "stop"
    sent.clear()
    raw, h = signed({"household_token": tok["household_token"], "amount_bucket": "5000_plus", "method": "gift_card",
                     "answers": {"protect_money": True, "rushed": True}})
    d = c.post("/api/f/bank/pretransfer", content=raw, headers=h).json()
    assert d["decision"] == "stop" and d["cool_off_minutes"] == 1440 and any("protect" in x.lower() for x in d["reasons"]) and "gift cards" in d["reasons"][0]
    assert sent and sent[-1][1] == "payment_bank" and sent[-1][3] is True
    assert c.get("/api/f/bank/link", headers=DEV).json()["links"][0]["uses"] == 4


def test_armed_household_and_money_warning_force_stop(tmp_path):
    c, admin, store, sent, tok = setup(tmp_path)
    c.post("/api/f/computers/event", json={"machine": "DEN-PC", "kind": "danger"}, headers=DEV)   # arms the pause
    raw, h = signed({"household_token": tok["household_token"], "amount_bucket": "under_100", "method": "card"})
    d = c.post("/api/f/bank/pretransfer", content=raw, headers=h).json()
    assert d["decision"] == "stop" and d["armed"] is True and d["reasons"][0] == payment_pause.REMOTE_REASON
    payment_pause.disarm(store, "home")
    # no longer armed, but money to someone new right after that warning is still a stop (moneywatch rule)
    raw, h = signed({"household_token": tok["household_token"], "amount_bucket": "under_100", "method": "card", "recipient_new": True})
    d = c.post("/api/f/bank/pretransfer", content=raw, headers=h).json()
    assert d["decision"] == "stop" and d["armed"] is False and "someone new right after" in d["reasons"][0]
    raw, h = signed({"household_token": tok["household_token"], "amount_bucket": "under_100", "method": "card", "recipient_new": False})
    assert c.post("/api/f/bank/pretransfer", content=raw, headers=h).json()["decision"] == "go"


def test_signature_window_nonce_and_keys(tmp_path):
    c, admin, store, sent, tok = setup(tmp_path)
    body = {"household_token": tok["household_token"], "amount_bucket": "under_100", "method": "card"}
    raw, h = signed(body, secret="wrong")
    assert c.post("/api/f/bank/pretransfer", content=raw, headers=h).status_code == 401
    raw, h = signed(body, kid="nobody")
    assert c.post("/api/f/bank/pretransfer", content=raw, headers=h).status_code == 401
    raw, h = signed(body, ts=int(time.time()) - 6 * 60)
    assert c.post("/api/f/bank/pretransfer", content=raw, headers=h).status_code == 401       # outside the 5-minute window
    raw, h = signed(body, ts=int(time.time()) - 4 * 60)
    assert c.post("/api/f/bank/pretransfer", content=raw, headers=h).status_code == 200       # inside it
    raw, h = signed(body, nonce="short")
    assert c.post("/api/f/bank/pretransfer", content=raw, headers=h).status_code == 401
    # replay: the same signed request twice
    raw, h = signed(body)
    assert c.post("/api/f/bank/pretransfer", content=raw, headers=h).status_code == 200
    r = c.post("/api/f/bank/pretransfer", content=raw, headers=h)
    assert r.status_code == 401 and "already seen" in r.json()["detail"]
    # a tampered body with the old signature
    raw2, h2 = signed(body)
    tampered = raw2.replace(b"under_100", b"5000_plus")
    assert c.post("/api/f/bank/pretransfer", content=tampered, headers=h2).status_code == 401
    # the second partner key works too
    raw, h = signed(body, secret="second-secret", kid="other")
    assert c.post("/api/f/bank/pretransfer", content=raw, headers=h).status_code == 200
    # unknown / revoked household token
    raw, h = signed({**body, "household_token": "gh_nope"})
    assert c.post("/api/f/bank/pretransfer", content=raw, headers=h).status_code == 401
    # bad buckets / methods are 400 once the signature is good
    raw, h = signed({**body, "amount_bucket": "a_million"})
    assert c.post("/api/f/bank/pretransfer", content=raw, headers=h).status_code == 400
    assert not store.q("SELECT 1 FROM bank_pretransfers WHERE amount_bucket='a_million'")
    # a revoked household token
    c.delete(f"/api/f/bank/link/{tok['id']}", headers=DEV)
    raw, h = signed(body)
    assert c.post("/api/f/bank/pretransfer", content=raw, headers=h).status_code == 401


def test_unconfigured_is_clean(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, bankhook, extra_deps={"bank_env": {}})
    tok = c.post("/api/f/bank/link", headers=DEV).json()
    raw, h = signed({"household_token": tok["household_token"], "amount_bucket": "under_100", "method": "card"})
    r = c.post("/api/f/bank/pretransfer", content=raw, headers=h)
    assert r.status_code == 503 and "not switched on" in r.json()["detail"]
    assert c.get("/api/f/bank/link", headers=DEV).json()["configured"] is False
    assert bankhook.summary(store, "home")["configured"] is False


def test_openapi_document_is_public_and_complete(tmp_path):
    c, admin, store, sent, tok = setup(tmp_path)
    r = c.get("/api/f/pay/openapi.json")                       # no auth: it is documentation
    assert r.status_code == 200
    doc = r.json()
    assert doc["openapi"] == "3.1.0" and doc["info"]["title"]
    assert set(doc["paths"]) == {"/api/f/bank/pretransfer", "/api/f/bank/link", "/api/f/bank/link/{id}", "/api/f/pay/questions",
                                 "/api/f/pay/assess", "/api/f/pay/status", "/api/f/pay/openapi.json"}
    pt = doc["paths"]["/api/f/bank/pretransfer"]["post"]
    assert pt["security"] == [{"partnerSignature": []}] and {p["name"] for p in pt["parameters"]} == {"X-Guardian-Key-Id", "X-Guardian-Timestamp", "X-Guardian-Nonce"}
    req = doc["components"]["schemas"]["PreTransferRequest"]
    assert req["properties"]["amount_bucket"]["enum"] == list(payment_pause.AMOUNT_RISK)
    assert req["properties"]["method"]["enum"] == list(payment_pause.METHOD_RISK)
    assert doc["components"]["schemas"]["Decision"]["properties"]["decision"]["enum"] == ["go", "slow_down", "stop"]
    assert "HMAC-SHA256" in doc["components"]["securitySchemes"]["partnerSignature"]["description"]
    assert "never receives account numbers" in doc["info"]["description"]
    json.dumps(doc)                                              # serialisable by hand, not FastAPI's generator


def test_summary(tmp_path):
    store = Store(tmp_path / "s.db")
    store.ensure(bankhook.SCHEMA)
    assert bankhook.summary(store, "home")["links"] == 0
    bankhook.create_link(store, "home", "moms-phone")
    store.x("INSERT INTO bank_pretransfers(household,link_id,key_id,ts,method,amount_bucket,recipient_new,decision,armed) VALUES(?,?,?,?,?,?,?,?,?)",
            ("home", 1, "fifththird", int(time.time()), "wire", "5000_plus", 1, "stop", 0))
    s = bankhook.summary(store, "home")
    assert s["links"] == 1 and s["pretransfers_week"] == 1 and s["stops_week"] == 1
