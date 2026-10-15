"""Mount feature modules the way api.py's integrator will: an APIRouter plus the `deps` dict from CONTRACT.md."""
from fastapi import APIRouter, FastAPI, Header, HTTPException, Request
from fastapi.testclient import TestClient

from guardian.guardian_features.store import Store

DEV = {"Authorization": "Bearer moms-phone"}
DAD = {"Authorization": "Bearer dads-phone"}
KID = {"Authorization": "Bearer kids-phone"}


def build(tmp_path, *modules, extra_deps=None):
    """-> (client, admin_client, store, sent, deps, mount_results)
    client has no session; admin_client carries the admin session cookie (the real require_auth is cookie-based)."""
    app = FastAPI()
    r = APIRouter()
    sent = []

    def require_auth(request: Request) -> None:
        if request.cookies.get("sess") != "ok":
            raise HTTPException(401, "Sign in")

    def device_auth(authorization: str = Header(default="")) -> str:
        if not authorization.startswith("Bearer "):
            raise HTTPException(401, "Not linked")
        return authorization[7:]

    async def notify(device, category, message, escalate=False):
        sent.append((device, category, message, escalate))

    store = Store(tmp_path / "f.db")
    deps = {"store": store, "ai": None, "checker": None, "habits": None, "breach": None, "notify": notify,
            "device_auth": device_auth, "require_auth": require_auth, "household_of": lambda d: "home",
            "check_site": None, "app": app}
    deps.update(extra_deps or {})
    results = [m.mount(r, deps) for m in modules]
    app.include_router(r)
    return TestClient(app), TestClient(app, cookies={"sess": "ok"}), store, sent, deps, results
