"""Part 4 agents: registry + gag_ tokens, limit floors, auth dependencies, and the MCP server at POST /mcp."""
import json

from fastapi import Depends
from features_harness import DAD, DEV, KID, build
from purchases_fake import FakeBudget, FakePurchases

from guardian.guardian_features import agents, mcp_server

LIM = {"per_purchase_max": 100, "daily_max": 150, "allowed_categories": [], "allowed_merchants": [],
       "require_confirm_new_merchant": True}


def setup(tmp_path, limits=None, **extra):
    fake = FakePurchases()
    c, admin, store, sent, deps, _ = build(tmp_path, agents, extra_deps={"purchases_mod": fake, "budget_mod": FakeBudget(),
                                                                          **extra})
    a = c.post("/api/f/agents", json={"name": "Shopping helper", "limits": limits or LIM}, headers=DEV).json()
    return c, admin, store, deps, fake, a


def rpc(c, token, method, params=None, id_=1, headers=None):
    msg = {"jsonrpc": "2.0", "method": method, **({"id": id_} if id_ is not None else {}),
           **({"params": params} if params is not None else {})}
    h = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream", **(headers or {})}
    return c.post("/mcp", content=json.dumps(msg), headers={"content-type": "application/json", **h})


def tool(c, token, name, args=None):
    r = rpc(c, token, "tools/call", {"name": name, "arguments": args or {}})
    assert r.status_code == 200, r.text
    return r.json()["result"]


BUY = {"merchant": "target.com", "items": [{"name": "Paper towels", "qty": 2, "price": 6.0}], "total": 12.0}


# ---------------- registry ----------------
def test_create_list_limits_revoke(tmp_path):
    c, admin, store, deps, fake, a = setup(tmp_path)
    assert a["id"].startswith("agt_") and a["token"].startswith("gag_") and a["limits"]["per_purchase_max"] == 100
    assert a["member"] == "moms-phone" and "shown only once" in a["note"]
    assert a["mcp"]["url"].endswith("/mcp") and a["mcp"]["http"]["mcpServers"]["guardian"]["headers"]["Authorization"] == "Bearer " + a["token"]
    assert a["mcp"]["stdio"]["mcpServers"]["guardian"]["env"]["GUARDIAN_AGENT_TOKEN"] == a["token"]
    row = store.q("SELECT token_hash FROM agents")[0]
    assert row["token_hash"] != a["token"] and len(row["token_hash"]) == 64                     # sha256 at rest
    lst = c.get("/api/f/agents", headers=DEV).json()
    assert [x["id"] for x in lst["agents"]] == [a["id"]] and "token" not in lst["agents"][0] and lst["agents"][0]["active"]
    assert set(lst["levels"]) == set(agents.LEVELS)
    assert c.get("/api/f/agents", headers=DAD).json()["agents"] == [] and admin.get("/api/f/agents").json()["agents"]
    r = c.post(f"/api/f/agents/{a['id']}/limits", json={"limits": {"daily_max": 300, "allowed_categories": ["groceries"]}}, headers=DEV)
    assert r.json()["limits"]["daily_max"] == 300 and r.json()["limits"]["per_purchase_max"] == 100
    assert c.post(f"/api/f/agents/{a['id']}/limits", json={"per_purchase_max": 20}, headers=DEV).json()["limits"]["per_purchase_max"] == 20
    assert c.post(f"/api/f/agents/{a['id']}/limits", json={"allowed_categories": ["yachts"]}, headers=DEV).status_code == 400
    assert c.post(f"/api/f/agents/{a['id']}/limits", json={"daily_max": -5}, headers=DEV).status_code == 400
    assert c.post(f"/api/f/agents/{a['id']}/limits", json={"daily_max": 1}, headers=DAD).status_code == 403
    assert c.post("/api/f/agents/agt_nope/limits", json={"daily_max": 1}, headers=DEV).status_code == 404
    assert c.post("/api/f/agents", json={"name": ""}, headers=DEV).status_code == 400
    assert c.post("/api/f/agents", json={"name": "x"}).status_code == 401
    assert c.delete(f"/api/f/agents/{a['id']}", headers=DEV).json()["ok"]
    assert agents.resolve_token(store, a["token"]) is None
    assert rpc(c, a["token"], "ping").status_code == 401                                           # stops at once
    assert agents.summary(store, "home")["revoked"] == 1


def test_caregiver_cannot_add_or_change_agents(tmp_path):
    c, admin, store, deps, fake, a = setup(tmp_path, roles_of=lambda h: {"kids-phone": "caregiver"})
    assert c.post("/api/f/agents", json={"name": "x"}, headers=KID).status_code == 403
    assert c.delete(f"/api/f/agents/{a['id']}", headers=KID).status_code == 403


def test_agent_level_floors():
    info = {"active": True, "limits": dict(LIM), "spent_today": 0.0}
    L = lambda **k: agents.level_for(info, **{"amount": 10, "category": "shopping", "merchant": "target.com", **k})["level"]  # noqa: E731
    assert L() == "notify"                                                          # never silent
    assert L(merchant_new=True) == "confirm"
    info["limits"]["require_confirm_new_merchant"] = False
    assert L(merchant_new=True) == "notify"
    assert L(amount=120) == "family"                                                # over per_purchase_max
    assert L(category="gift_cards") == "block" and L(category="crypto") == "block" and L(category="money_transfer") == "block"
    info["limits"]["allowed_categories"] = ["gift_cards", "groceries"]
    assert L(category="gift_cards") == "family"                                     # explicitly allowed -> still L3
    assert L(category="shopping") == "block" and L(category="groceries") == "notify"  # outside allowed categories
    info["limits"]["allowed_categories"] = []
    info["limits"]["allowed_merchants"] = ["target.com"]
    assert L(merchant="www.target.com") == "notify" and L(merchant="shop.target.com") == "notify" and L(merchant="evil.com") == "block"
    info["limits"]["allowed_merchants"] = []
    info["spent_today"] = 140.0
    r = agents.level_for(info, amount=20, category="shopping")
    assert r["level"] == "block" and "daily limit" in r["reasons"][-1]              # over daily_max
    assert agents.level_for(None, amount=1, category="other")["level"] == "block"
    assert agents.level_for({**info, "active": False}, amount=1, category="other")["level"] == "block"


def test_deps_providers_and_daily_spend(tmp_path):
    c, admin, store, deps, fake, a = setup(tmp_path)
    info = deps["agent_limits"](a["id"])
    assert info["name"] == "Shopping helper" and info["limits"]["daily_max"] == 150 and info["spent_today"] == 0
    assert deps["agent_limits"]("agt_nope") is None
    assert deps["agent_level"](a["id"], amount=5, category="groceries", merchant="kroger.com", merchant_new=True)["level"] == "confirm"
    agents.record_spend(store, a["id"], "pr_1", 100)
    agents.record_spend(store, a["id"], "pr_1", 100)                                # idempotent per request
    assert deps["agent_limits"](a["id"])["spent_today"] == 100
    assert deps["agent_level"](a["id"], amount=60, category="groceries")["level"] == "block"
    # approved agent rows in purchases.py's own table count too (read defensively)
    store.x("CREATE TABLE purchase_requests (id TEXT PRIMARY KEY, actor_id TEXT, amount REAL, decision TEXT, ts INTEGER)")
    store.x("INSERT INTO purchase_requests VALUES ('pr_2', ?, 25, 'approved', strftime('%s','now'))", (a["id"],))
    store.x("INSERT INTO purchase_requests VALUES ('pr_1', ?, 100, 'approved', strftime('%s','now'))", (a["id"],))
    store.x("INSERT INTO purchase_requests VALUES ('pr_3', ?, 999, 'declined', strftime('%s','now'))", (a["id"],))
    assert agents.spent_today(store, a["id"]) == 125


def test_auth_dependencies(tmp_path):
    c, admin, store, deps, fake, a = setup(tmp_path)
    app = deps["app"]

    @app.get("/t/agent")
    async def t_agent(who=Depends(agents.agent_auth(deps))):
        return who

    @app.get("/t/either")
    async def t_either(who=Depends(agents.device_or_agent(deps))):
        return who

    tok = {"Authorization": "Bearer " + a["token"]}
    w = c.get("/t/agent", headers=tok).json()
    assert w == {"kind": "agent", "id": a["id"], "name": "Shopping helper", "member": "moms-phone", "household": "home"}
    assert c.get("/t/agent", headers=DEV).status_code == 401 and c.get("/t/agent").status_code == 401
    assert c.get("/t/either", headers=tok).json()["kind"] == "agent"
    h = c.get("/t/either", headers=DEV).json()
    assert h["kind"] == "human" and h["id"] == "moms-phone" and h["member"] == "moms-phone"
    assert c.get("/t/either", headers={"Authorization": "Bearer gag_forged"}).status_code == 401   # never falls to device
    assert c.get("/t/either").status_code == 401


# ---------------- MCP ----------------
def test_mcp_handshake_and_transport(tmp_path):
    c, admin, store, deps, fake, a = setup(tmp_path)
    t = a["token"]
    r = rpc(c, t, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}})
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    res = r.json()
    assert res["jsonrpc"] == "2.0" and res["id"] == 1
    assert res["result"]["protocolVersion"] == "2025-06-18" and res["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert res["result"]["serverInfo"]["name"] == "guardian" and "approved" in res["result"]["instructions"]
    assert rpc(c, t, "initialize", {"protocolVersion": "1999-01-01"}).json()["result"]["protocolVersion"] == "2025-06-18"
    n = rpc(c, t, "notifications/initialized", id_=None, headers={"MCP-Protocol-Version": "2025-06-18"})
    assert n.status_code == 202 and n.content == b""
    assert rpc(c, t, "ping", id_="p1").json() == {"jsonrpc": "2.0", "id": "p1", "result": {}}
    # errors
    assert rpc(c, t, "resources/list").json()["error"]["code"] == -32601
    assert rpc(c, t, "tools/call", {"name": "nope", "arguments": {}}).json()["error"]["code"] == -32602
    assert rpc(c, t, "tools/call", "not-an-object").json()["error"]["code"] == -32602
    h = {"Authorization": "Bearer " + t, "content-type": "application/json"}
    bad = c.post("/mcp", content=b"{not json", headers=h)
    assert bad.status_code == 400 and bad.json()["error"]["code"] == -32700 and bad.json()["id"] is None
    batch = c.post("/mcp", content=json.dumps([{"jsonrpc": "2.0", "id": 1, "method": "ping"}]), headers=h)
    assert batch.status_code == 400 and batch.json()["error"]["code"] == -32600 and "Batches" in batch.json()["error"]["message"]
    assert c.post("/mcp", content=json.dumps({"jsonrpc": "1.0", "id": 1, "method": "ping"}), headers=h).json()["error"]["code"] == -32600
    assert c.post("/mcp", content=json.dumps({"jsonrpc": "2.0", "id": 7, "result": {}}), headers=h).status_code == 202
    assert rpc(c, t, "ping", headers={"MCP-Protocol-Version": "2023-01-01"}).status_code == 400
    assert c.get("/mcp", headers=h).status_code == 405 and c.delete("/mcp", headers=h).status_code == 405
    # browser origins must be this host
    assert rpc(c, t, "ping", headers={"Origin": "https://evil.example"}).status_code == 403
    assert rpc(c, t, "ping", headers={"Origin": "http://testserver"}).status_code == 200


def test_mcp_auth_required_on_every_call(tmp_path):
    c, admin, store, deps, fake, a = setup(tmp_path)
    for tok in ("", "gag_wrong", "moms-phone"):
        r = rpc(c, tok, "initialize", {"protocolVersion": "2025-06-18"})
        assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Bearer")
        assert r.json()["error"]["code"] == -32001
    r = c.post("/mcp", content=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}), headers={"content-type": "application/json"})
    assert r.status_code == 401


def test_mcp_tools_list_schemas(tmp_path):
    c, admin, store, deps, fake, a = setup(tmp_path)
    tools = rpc(c, a["token"], "tools/list").json()["result"]["tools"]
    names = [t["name"] for t in tools]
    assert names == ["guardian_request_purchase", "guardian_purchase_status", "guardian_verify_merchant",
                     "guardian_budget_remaining", "guardian_explain_decision", "guardian_policy"]
    by = {t["name"]: t for t in tools}
    for t in tools:
        s = t["inputSchema"]
        assert s["type"] == "object" and s["additionalProperties"] is False and t["description"] and t["title"]
        assert isinstance(t["annotations"]["readOnlyHint"], bool)
    rp = by["guardian_request_purchase"]["inputSchema"]
    assert rp["required"] == ["merchant", "items", "total"] and set(rp["properties"]) == {"merchant", "items", "total", "currency", "cart_url"}
    assert rp["properties"]["items"]["items"]["required"] == ["name", "qty", "price"]
    assert by["guardian_purchase_status"]["inputSchema"]["required"] == ["request_id"]
    assert by["guardian_verify_merchant"]["inputSchema"]["required"] == ["domain"]
    assert "required" not in by["guardian_budget_remaining"]["inputSchema"]
    assert by["guardian_policy"]["inputSchema"]["properties"] == {}
    assert by["guardian_request_purchase"]["annotations"]["readOnlyHint"] is False


def test_mcp_request_purchase_approved_pending_declined(tmp_path):
    c, admin, store, deps, fake, a = setup(tmp_path)
    t = a["token"]
    res = tool(c, t, "guardian_request_purchase", {**BUY, "cart_url": "https://www.target.com/checkout?s=1"})
    d = res["structuredContent"]
    assert res["isError"] is False and json.loads(res["content"][0]["text"]) == d and res["content"][0]["type"] == "text"
    assert d["decision"] == "approved" and d["level"] == "notify" and d["approval_token"].startswith("ga_")
    assert d["cart_hash"] == fake.cart_hash("target.com", BUY["items"], 12.0, "USD") and "works once" in d["next_step"]
    req = fake.calls[-1]
    assert req["channel"] == "agent" and req["actor"] == {"kind": "agent", "id": a["id"], "name": "Shopping helper"}
    assert req["merchant"] == {"name": "target.com", "domain": "target.com"} and req["member"] == "moms-phone"
    assert deps["agent_limits"](a["id"])["spent_today"] == 12.0
    # pending -> poll status -> approved after the member says yes
    big = {"merchant": "Best Buy", "items": [{"name": "Headphones", "qty": 1, "price": 60}], "total": 60}
    p = tool(c, t, "guardian_request_purchase", big)["structuredContent"]
    assert p["decision"] == "pending" and p["level"] == "confirm" and "approval_token" not in p and "guardian_purchase_status" in p["next_step"]
    s = tool(c, t, "guardian_purchase_status", {"request_id": p["request_id"]})["structuredContent"]
    assert s["decision"] == "pending"
    fake.decide(p["request_id"], True)
    s = tool(c, t, "guardian_purchase_status", {"request_id": p["request_id"]})["structuredContent"]
    assert s["decision"] == "approved" and s["approval_token"].startswith("ga_")
    assert deps["agent_limits"](a["id"])["spent_today"] == 72.0
    # an agent floor of L4 (gift cards not allowed) -> declined
    g = tool(c, t, "guardian_request_purchase", {"merchant": "giftcardmall.com", "total": 50,
                                                 "items": [{"name": "Gift card", "qty": 1, "price": 50, "category": "gift_cards"}]})
    gd = g["structuredContent"]
    assert g["isError"] is False and gd["decision"] == "declined" and gd["level"] == "block" and "Do not buy" in gd["next_step"]
    assert any("gift cards" in x for x in gd["reasons"])
    # explain
    e = tool(c, t, "guardian_explain_decision", {"request_id": gd["request_id"]})["structuredContent"]
    assert e["level"] == "block" and e["level_number"] == 4 and e["level_text"].startswith("L4") and e["reasons"]
    assert "never lower" in e["how_levels_work"]


def test_mcp_defence_in_depth_blocks_even_if_engine_approves(tmp_path):
    c, admin, store, deps, fake, a = setup(tmp_path, limits={**LIM, "daily_max": 10})
    deps.pop("agent_level")                                    # an engine that forgot the agent floors
    d = tool(c, a["token"], "guardian_request_purchase", BUY)["structuredContent"]
    assert d["decision"] == "declined" and d["level"] == "block" and "approval_token" not in d


def test_mcp_tool_errors_are_iserror(tmp_path):
    c, admin, store, deps, fake, a = setup(tmp_path)
    t = a["token"]
    for args in ({"merchant": "x.com", "items": [], "total": 5},                       # minItems
                 {"merchant": "x.com", "items": [{"name": "a", "qty": 1, "price": 1}], "total": -1},
                 {"merchant": "x.com", "items": [{"name": "a", "qty": 1.5, "price": 1}], "total": 1},
                 {"merchant": "x.com", "items": [{"name": "a", "qty": 1, "price": 1}], "total": 1, "currency": "usd"},
                 {"merchant": "x.com", "items": [{"name": "a", "qty": 1, "price": 1}], "total": 1, "tip": 3},
                 {"items": [{"name": "a", "qty": 1, "price": 1}], "total": 1}):
        r = tool(c, t, "guardian_request_purchase", args)
        assert r["isError"] is True and r["content"][0]["type"] == "text" and "structuredContent" not in r
    r = tool(c, t, "guardian_purchase_status", {"request_id": "pr_not_mine"})
    assert r["isError"] and "no purchase request" in r["content"][0]["text"].lower()
    # another agent cannot read this agent's requests
    other = c.post("/api/f/agents", json={"name": "Other"}, headers=DEV).json()
    mine = tool(c, t, "guardian_request_purchase", BUY)["structuredContent"]["request_id"]
    assert tool(c, other["token"], "guardian_purchase_status", {"request_id": mine})["isError"] is True
    assert tool(c, t, "guardian_verify_merchant", {"domain": "nodots"})["isError"] is True
    # no purchases module -> isError, plain words
    deps["purchases_mod"] = None
    import guardian.guardian_features.agents as ag
    orig = ag.purchases_mod
    ag.purchases_mod = lambda d: None
    try:
        r = tool(c, t, "guardian_request_purchase", BUY)
        assert r["isError"] and "not switched on" in r["content"][0]["text"]
    finally:
        ag.purchases_mod = orig


def test_mcp_rate_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_server, "RATE_N", 3)
    c, admin, store, deps, fake, a = setup(tmp_path)
    for _ in range(3):
        assert tool(c, a["token"], "guardian_request_purchase", BUY)["isError"] is False
    r = tool(c, a["token"], "guardian_request_purchase", BUY)
    assert r["isError"] and "Too many" in r["content"][0]["text"]


def test_mcp_verify_merchant_budget_policy(tmp_path):
    def check_site(url):
        if "scamshop" in url:
            return {"score": 95, "action": "block", "reasons": ["Reported by many people as a fake shop"], "category": "fraud"}
        return {"score": 0, "action": "allow", "reasons": [], "category": "none"}
    c, admin, store, deps, fake, a = setup(tmp_path, check_site=check_site)
    t = a["token"]
    v = tool(c, t, "guardian_verify_merchant", {"domain": "https://www.scamshop.top/cart"})["structuredContent"]
    assert v["domain"] == "scamshop.top" and v["verdict"] == "scam_likely" and v["known_bad"] and "Do not buy" in v["advice"]
    assert "Reported by many people as a fake shop" in v["reasons"]
    ok = tool(c, t, "guardian_verify_merchant", {"domain": "target.com"})["structuredContent"]
    assert ok["verdict"] == "looks_ok" and ok["known_bad"] is False
    b = tool(c, t, "guardian_budget_remaining", {})["structuredContent"]
    assert {e["category"]: e["remaining"] for e in b["envelopes"]} == {"groceries": 90.0, "shopping": 150.0}
    one = tool(c, t, "guardian_budget_remaining", {"category": "dining"})["structuredContent"]
    assert one["envelopes"][0]["remaining"] is None and "No budget" in one["note"]
    assert tool(c, t, "guardian_budget_remaining", {"category": "yachts"})["isError"] is True
    pol = tool(c, t, "guardian_policy")["structuredContent"]
    assert pol["agent"]["id"] == a["id"] and pol["limits"]["per_purchase_max"] == 100 and pol["remaining_today"] == 150
    assert any("Gift cards" in x for x in pol["rules"]) and any("L2" in x for x in pol["rules"])


def test_validator_subset():
    s = mcp_server.TOOL_BY_NAME["guardian_request_purchase"]["inputSchema"]
    assert mcp_server.validate(s, {"merchant": "a.com", "items": [{"name": "x", "qty": 1, "price": 0}], "total": 1}) is None
    assert "required" in mcp_server.validate(s, {"merchant": "a.com", "total": 1})
    assert "number" in mcp_server.validate(s, {"merchant": "a.com", "items": [{"name": "x", "qty": 1, "price": True}], "total": 1})


def test_wired_into_real_app(tmp_path, monkeypatch):
    """The integrator's step, simulated: agents + cards in AREA_MODULES of the real app (real tokens, real device_auth)."""
    from pathlib import Path

    import httpx
    from fastapi.testclient import TestClient

    from guardian.api import Context, create_app
    from guardian.config import Settings
    from guardian.db import DB
    from guardian.feeds import FeedStore
    from guardian.guardian_features import api as fapi
    from guardian.llm import LLMJudge
    from guardian.notify import Notifier
    from guardian.pipeline import Detector, DeviceRegistry
    from guardian.wireguard import WireGuardManager

    mods = list(fapi.AREA_MODULES)
    mods[mods.index("assurance"):mods.index("assurance")] = ["agents", "cards"]
    monkeypatch.setattr(fapi, "AREA_MODULES", tuple(mods))
    s = Settings(data_dir=Path(tmp_path), offline=True, admin_password="correct horse", session_secret="x" * 64,
                 public_host="home.example.net", lan_subnets="192.168.1.0/24", wg_enabled=False, testing_phase=True)
    db = DB(":memory:")
    http = httpx.AsyncClient()
    feeds = FeedStore(s)
    notifier = Notifier(s, http)
    det = Detector(s, db, feeds, notifier, http, http, LLMJudge(s, http))
    c = TestClient(create_app(Context(s, db, det, DeviceRegistry(db, s), WireGuardManager(s, db), feeds, notifier)))
    assert c.post("/api/login", json={"password": "correct horse"}).status_code == 200
    tok = c.post("/api/devices/tokens", json={"name": "Mom's phone", "kind": "phone"}).json()["token"]
    ph = {"authorization": f"Bearer {tok}"}
    a = c.post("/api/f/agents", json={"name": "Helper"}, headers=ph)
    assert a.status_code == 200, a.text
    a = a.json()
    assert a["mcp"]["url"] == "https://home.example.net/mcp"
    assert rpc(c, a["token"], "initialize", {"protocolVersion": "2025-06-18"}).json()["result"]["serverInfo"]["name"] == "guardian"
    assert len(rpc(c, a["token"], "tools/list").json()["result"]["tools"]) == 6
    assert tool(c, a["token"], "guardian_policy")["structuredContent"]["agent"]["name"] == "Helper"
    assert rpc(c, tok, "ping").status_code == 401                                   # a phone token is not an agent token
    card = c.post("/api/f/cards", json={"label": "Practice"}, headers=ph).json()
    sim = c.post(f"/api/f/cards/{card['id']}/simulate", json={"merchant": {"name": "Kroger", "mcc": "5411"}, "amount": 5}, headers=ph)
    assert sim.status_code == 200 and sim.json()["simulated"] is True and "approved" in sim.json()
    fam = c.get("/api/f/family").json()
    assert fam["agents"]["agents"] == 1 and fam["cards"]["cards"] == 1
