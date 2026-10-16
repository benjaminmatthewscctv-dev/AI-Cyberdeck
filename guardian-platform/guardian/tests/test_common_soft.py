"""common.device_or_admin must work with an integrator whose module uses `from __future__ import annotations`
(string type hints): the real api.py's require_auth(request: Request) is exactly that."""
from __future__ import annotations

import inspect

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.testclient import TestClient

from guardian.guardian_features.common import device_or_admin, soft


def require_auth(request: Request) -> None:          # annotation is the STRING "Request" in this module
    if request.cookies.get("sess") != "ok":
        raise HTTPException(401, "Sign in")


def device_auth(authorization: str = Header(default="")) -> str:
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "Not linked")
    return authorization[7:]


def test_soft_resolves_string_annotations():
    assert require_auth.__annotations__["request"] == "Request"
    assert inspect.signature(soft(require_auth)).parameters["request"].annotation is Request


def test_device_or_admin_with_future_annotations():
    app = FastAPI()
    either = device_or_admin(device_auth, require_auth)

    @app.get("/x")
    async def x(device=__import__("fastapi").Depends(either)):
        return {"device": device}

    c = TestClient(app)
    assert c.get("/x").status_code == 401
    assert c.get("/x", headers={"Authorization": "Bearer p"}).json() == {"device": "p"}
    assert TestClient(app, cookies={"sess": "ok"}).get("/x").json() == {"device": None}
