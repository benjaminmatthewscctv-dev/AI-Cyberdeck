"""Part 11: the household's tier (GUARDIAN_APPS) is enforced by the node itself. In a household without the money
app the purchase, budget, card and assistant routes are refused with X-App-Off; the protections stay open."""
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from guardian.guardian_features.common import MONEY_PATHS, is_money_path

DEV = {"Authorization": "Bearer moms-phone"}


class _AI:
    configured = False
    def available(self): return False
    async def health(self): return False
    async def judge(self, *a, **k): return None
    async def write(self, *a, **k): return None


def _client(tmp_path):
    from guardian.guardian_features.api import mount_features
    app = FastAPI()

    def require_auth(x_admin: str = Header(default="")):
        if x_admin != "yes":
            raise HTTPException(401)

    def device_auth(authorization: str = Header(default="")):
        if not authorization.startswith("Bearer "):
            raise HTTPException(401)
        return authorization[7:]

    mount_features(app, require_auth=require_auth, device_auth=device_auth, db_path=tmp_path / "f.db", ai=_AI())
    return TestClient(app), app


def test_money_paths():
    for p in ("/api/f/purchases", "/api/f/purchases/pending", "/api/f/budget/suggest", "/api/f/cards/{id}/controls",
              "/api/f/agents", "/mcp"):
        assert is_money_path(p), p
    # protections that are not the money app
    for p in ("/api/f/money/event", "/api/f/bank/pretransfer", "/api/f/pay/assess", "/api/f/safeword", "/api/f/check",
              "/api/f/purchasesx", "/api/f/advisor/ask", "/mcpx"):
        assert not is_money_path(p), p


def test_every_money_route_is_gated(tmp_path, monkeypatch):
    c, app = _client(tmp_path)
    monkeypatch.setenv("GUARDIAN_APPS", "security")
    paths = app.openapi()["paths"]
    money = [(m, p) for p, ops in paths.items() if is_money_path(p) for m in ops]
    assert {p for p in MONEY_PATHS if any(q == p or q.startswith(p + "/") for _, q in money)} == set(MONEY_PATHS)
    for method, path in money:
        r = c.request(method.upper(), path.replace("{", "").replace("}", ""), headers=DEV)
        assert r.status_code == 403 and r.headers.get("x-app-off") == "money", (method, path, r.status_code)


def test_security_tier_refuses_money_routes_and_keeps_protections(tmp_path, monkeypatch):
    c, _ = _client(tmp_path)
    monkeypatch.delenv("GUARDIAN_APPS", raising=False)
    assert c.get("/api/f/purchases/pending", headers=DEV).status_code == 200

    monkeypatch.setenv("GUARDIAN_APPS", "security")
    for method, path in (("get", "/api/f/purchases/pending"), ("get", "/api/f/budget"), ("get", "/api/f/cards"),
                         ("get", "/api/f/agents"), ("post", "/mcp")):
        r = getattr(c, method)(path, headers=DEV)
        assert r.status_code == 403 and r.headers.get("x-app-off") == "money", path
        assert "not switched on" in r.json()["detail"]
    assert c.get("/api/f/safeword", headers=DEV).status_code == 200            # a protection: every tier
    assert c.get("/api/f/pay/questions", headers=DEV).status_code == 200

    monkeypatch.setenv("GUARDIAN_APPS", "money")                               # the money tier runs them
    assert c.get("/api/f/purchases/pending", headers=DEV).status_code == 200
    monkeypatch.setenv("GUARDIAN_APPS", "typo")                                # unknown means both
    assert c.get("/api/f/purchases/pending", headers=DEV).status_code == 200
