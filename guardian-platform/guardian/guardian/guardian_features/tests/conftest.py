import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient


class FakeAI:
    configured = True
    def __init__(self, score=None, online=True):
        self.score, self.online, self.calls = score, online, 0
    def available(self): return self.online
    async def health(self): return self.online
    async def judge(self, task, content, max_chars=6000):
        self.calls += 1
        if not self.online or self.score is None: return None
        return {"score": self.score, "category": "ai_flagged", "reasons": ["AI saw a pattern"], "advice": "AI advice"}
    async def write(self, instruction, facts, max_tokens=350):
        return "AI wrote this." if self.online else None


@pytest.fixture
def make_app(tmp_path):
    def _make(ai=None, check_site=None, lookup_caller=None):
        from guardian.guardian_features.api import mount_features
        app = FastAPI()
        sent = []
        def require_auth(x_admin: str = Header(default="")):
            if x_admin != "yes": raise HTTPException(401)
        def device_auth(authorization: str = Header(default="")):
            if not authorization.startswith("Bearer "): raise HTTPException(401)
            return authorization[7:]
        async def notify(device, category, message, escalate=False):
            sent.append((device, category, message, escalate))
        f = mount_features(app, require_auth=require_auth, device_auth=device_auth,
                           check_site=check_site, lookup_caller=lookup_caller, notify=notify,
                           db_path=tmp_path / "f.db", ai=ai or FakeAI(online=False))
        return TestClient(app), f, sent
    return _make

DEV = {"Authorization": "Bearer moms-phone"}
ADMIN = {"x-admin": "yes"}
