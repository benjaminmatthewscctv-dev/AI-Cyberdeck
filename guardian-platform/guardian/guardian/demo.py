"""Dashboard preview with sample data. No DNS, no WireGuard, no admin rights needed.

    python -m guardian.demo        then open http://localhost:8080  (password: demo)
"""
from __future__ import annotations

import tempfile
import time
from pathlib import Path

import httpx
import uvicorn

from .api import Context, create_app
from .config import Settings
from .db import DB
from .feeds import FeedStore
from .llm import LLMJudge
from .notify import Notifier
from .pipeline import Detector, DeviceRegistry
from .wireguard import WireGuardManager


def build():
    tmp = Path(tempfile.mkdtemp(prefix="guardian-demo-"))
    s = Settings(data_dir=tmp, offline=True, admin_password="demo", session_secret="demo" * 16,
                 public_host="", wg_enabled=False)
    db = DB(tmp / "demo.db")
    ipad = db.add_device("Mom's iPad", "10.8.0.2", "wireguard", "strict", "dns_only", "x", "y")
    laptop = db.add_device("Dad's laptop", "192.168.1.40", "lan", "standard")
    now = time.time()
    db.add_event(ipad, "Mom's iPad", "microsoft-support-alert.xyz", "microsoft-support-alert.xyz", "fake_support",
                 91, ["Shows fake virus or 'computer locked' warnings", "Pushes you to call a phone number for help",
                      "Address was registered only 3 days ago"], "pending")
    db.run("UPDATE events SET ts=? WHERE id=1", (now - 240,))
    db.add_event(laptop, "Dad's laptop", "secure-chase-verify.top", "secure-chase-verify.top",
                 "credential_harvest", 84, ["Asks for a password while claiming to be Chase"], "denied")
    db.add_event(laptop, "Dad's laptop", "cdn.malware-host.example", "malware-host.example", "known_threat", 100,
                 ["Listed as dangerous by urlhaus"], "blocked")
    db.add_stats(4812, 3)
    http = httpx.AsyncClient()
    feeds = FeedStore(s)
    notifier = Notifier(s, http)
    det = Detector(s, db, feeds, notifier, http, http, LLMJudge(s, http))
    wg = WireGuardManager(s, db)
    wg.status_message = "Remote access is off in the preview."
    return create_app(Context(s, db, det, DeviceRegistry(db, s), wg, feeds, notifier))


if __name__ == "__main__":
    uvicorn.run(build(), host="127.0.0.1", port=8080)
