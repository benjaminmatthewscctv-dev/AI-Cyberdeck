import asyncio
from pathlib import Path

import httpx
import pytest

from guardian import content, rdap
from guardian.config import Settings
from guardian.db import DB
from guardian.feeds import FeedStore
from guardian.llm import LLMJudge
from guardian.pipeline import Detector, Device


class FakeNotifier:
    def __init__(self):
        self.sent = []

    async def hold(self, device_name, category):
        self.sent.append((device_name, category))


@pytest.fixture
def env(tmp_path, monkeypatch):
    s = Settings(data_dir=Path(tmp_path), offline=True, deep_check_budget_s=1.0)
    db = DB(":memory:")
    feeds = FeedStore(s)
    feeds.bad_hosts = {"known-evil.example.com"}
    feeds.bad_source = {"known-evil.example.com": "urlhaus"}
    notifier = FakeNotifier()

    async def no_age(client, reg, timeout=1.5):
        return None

    async def fake_inspect(client, host, timeout):
        return content.ContentResult()

    monkeypatch.setattr("guardian.pipeline.domain_age_days", no_age)
    monkeypatch.setattr(content, "inspect", fake_inspect)
    client = httpx.AsyncClient()
    det = Detector(s, db, feeds, notifier, client, client, LLMJudge(s, client))
    return s, db, det, notifier


async def test_popular_site_allowed(env):
    s, db, det, _ = env
    d = await det.decide("google.com.", Device(None, "Phone"))
    assert d.action == "allow"


async def test_feed_hit_blocks_subdomains(env):
    s, db, det, notifier = env
    d = await det.decide("www.known-evil.example.com", Device(None, "Phone"))
    assert d.action == "block"
    assert d.assessment.category == "known_threat"
    assert not notifier.sent  # known threats block quietly


async def test_scam_domain_is_held_and_notifies(env):
    s, db, det, notifier = env
    d = await det.decide("microsoft-support-alert.xyz", Device(7, "Mom's iPad"))
    await asyncio.sleep(0)
    assert d.action == "hold"
    assert notifier.sent == [("Mom's iPad", "fake_support")]
    assert db.list_events("pending")[0]["host"] == "microsoft-support-alert.xyz"
    # second lookup does not create a duplicate alert
    await det.decide("microsoft-support-alert.xyz", Device(7, "Mom's iPad"))
    await asyncio.sleep(0)
    assert len(notifier.sent) == 1


async def test_approval_override_allows(env):
    s, db, det, _ = env
    db.add_override("microsoft-support-alert.xyz", "allow", 7, 86400)
    d = await det.decide("microsoft-support-alert.xyz", Device(7, "Mom's iPad"))
    assert d.action == "allow"
    other = await det.decide("microsoft-support-alert.xyz", Device(8, "Dad's phone"))
    assert other.action == "hold"  # approval is per device


async def test_strict_mode_blocks_grey_zone(env):
    s, db, det, _ = env
    host = "chase-alerts.com"  # scores in the 50s
    assert (await det.decide(host, Device(1, "A", "standard"))).action == "allow"
    assert (await det.decide(host, Device(2, "B", "strict"))).action == "hold"


async def test_local_names_skipped(env):
    s, db, det, _ = env
    for name in ("printer.local", "router.lan", "1.1.168.192.in-addr.arpa", "localhost"):
        assert (await det.decide(name, Device(None, "x"))).assessment.source == "skipped"


def test_llm_cannot_clear_hard_evidence():
    from guardian.heuristics import Assessment
    a = Assessment(80, "remote_access", [], "deep")
    Detector._apply_llm(a, {"verdict": "safe", "category": "none", "confidence": 0.99, "reason": "Looks fine"})
    assert a.score == 80


def test_llm_can_escalate():
    from guardian.heuristics import Assessment
    a = Assessment(40, "impersonation", [], "deep")
    Detector._apply_llm(a, {"verdict": "malicious", "category": "credential_harvest", "confidence": 0.9,
                            "reason": "Fake bank login"})
    assert a.score >= 80 and a.category == "credential_harvest"


def test_openai_chat_turns_reasoning_off_and_falls_back(tmp_path):
    """gemma4 / qwen3 answer with empty content when their hidden reasoning eats the budget; the judge
    sends reasoning_effort=none and retries plainly for servers that reject the field."""
    import asyncio
    import httpx
    from guardian.llm import openai_chat
    seen = []

    def strict(req: httpx.Request):
        body = __import__("json").loads(req.content)
        seen.append(body.get("reasoning_effort"))
        if "reasoning_effort" in body:
            return httpx.Response(400, json={"error": "unknown field"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "{\"verdict\": \"safe\"}"}}]})
    client = httpx.AsyncClient(transport=httpx.MockTransport(strict))
    out = asyncio.run(openai_chat(client, "http://llm/v1", {}, {"model": "m", "messages": []}, 5))
    assert out["choices"][0]["message"]["content"].startswith("{") and seen == ["none", None]
