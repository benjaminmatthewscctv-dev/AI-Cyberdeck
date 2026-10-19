"""Part 5: the sentinel tells the server its loopback hook (POST /api/agent/hook) at run start and every 6 hours, so
the admin panel's "Link this browser" can hand the extension the port and secret. httpx.MockTransport, no network."""
import logging
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "guardian"))

from sentinel import interrupt  # noqa: E402
from sentinel.config import Config  # noqa: E402

SECRET = "hook-secret-for-tests-0123456789"


@pytest.fixture
def make_agent(tmp_path, monkeypatch):
    from sentinel import __main__ as main_mod
    monkeypatch.setattr(main_mod, "HOME", tmp_path)
    monkeypatch.setattr(main_mod, "LAST_COMPUTER_EVENT", tmp_path / "last_computer_event.json")

    def make(handler, **cfg):
        kw = {"server": "https://box.test", "token": "gd_agenttoken", "mode": "shadow", "listen_port": 8399,
              "hook_secret": SECRET, **cfg}
        ag = main_mod.Agent(Config(**kw))
        ag.overlay = interrupt.Overlay(available=False)
        ag.machine = "MOMS-PC"
        ag.seen = []

        def client():
            def h(req: httpx.Request) -> httpx.Response:
                ag.seen.append(req)
                return handler(req)
            return httpx.Client(base_url=ag.cfg.server, transport=httpx.MockTransport(h),
                                headers={"Authorization": f"Bearer {ag.cfg.token}"})
        ag.submitter.client = client
        return ag
    return make, main_mod


def test_registers_machine_port_and_secret_with_the_agent_token(make_agent):
    make, main_mod = make_agent
    ag = make(lambda req: httpx.Response(200, json={"ok": True}))
    assert ag.register_hook(1000.0) is True
    assert len(ag.seen) == 1
    req = ag.seen[0]
    assert req.method == "POST" and req.url.path == "/api/agent/hook"
    assert req.headers["authorization"] == "Bearer gd_agenttoken"
    import json
    assert json.loads(req.content) == {"machine": "MOMS-PC", "port": 8399, "secret": SECRET}
    assert ag._hook_next == 1000.0 + 6 * 3600


def test_not_linked_or_dry_run_sends_nothing(make_agent):
    make, main_mod = make_agent
    for cfg in ({"server": ""}, {"token": ""}):
        ag = make(lambda req: httpx.Response(200, json={"ok": True}), **cfg)
        assert ag.register_hook(5.0) is False
        assert ag.seen == []
    ag = make(lambda req: httpx.Response(200, json={"ok": True}))
    ag.dry_run = True
    assert ag.register_hook(5.0) is False and ag.seen == []


def test_failures_are_quiet_never_raise_and_never_log_the_secret(make_agent, caplog):
    make, main_mod = make_agent
    caplog.set_level(logging.DEBUG)

    def down(req):
        raise httpx.ConnectError("refused " + SECRET, request=req)    # even if an error echoed it, it is not logged
    ag = make(down)
    assert ag.register_hook(100.0) is False
    assert ag._hook_next == 100.0 + 30 * 60                            # retried sooner after a failure
    assert ag.register_hook(200.0) is False                            # a second failure in a row: not logged again
    ag2 = make(lambda req: httpx.Response(404, json={"detail": "Not Found"}))
    assert ag2.register_hook(100.0) is False
    ag3 = make(lambda req: httpx.Response(401, json={"detail": SECRET}))
    assert ag3.register_hook(100.0) is False
    text = caplog.text
    assert SECRET not in text and "gd_agenttoken" not in text
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    hook_lines = [r for r in caplog.records if "browser hook" in r.getMessage()]
    assert len(hook_lines) == 3                                        # once per agent, not once per try
    assert "status 404" in text and "ConnectError" in text


def test_run_registers_at_start_and_tick_repeats_every_six_hours(make_agent, monkeypatch):
    make, main_mod = make_agent
    ag = make(lambda req: httpx.Response(200, json={"ok": True}))
    monkeypatch.setattr(ag.feed, "start", lambda: None)
    monkeypatch.setattr(ag.feed, "stop", lambda: None)

    ticks = {"n": 0}

    def fake_tick():
        ticks["n"] += 1
        raise KeyboardInterrupt                    # stop the loop after the start-up registration
    monkeypatch.setattr(ag, "tick", fake_tick)
    ag.run()
    assert len(ag.seen) == 1 and ticks["n"] == 1

    # the real tick: nothing again until 6 h have passed, then once more
    real_tick = lambda: main_mod.Agent.tick(ag)   # noqa: E731
    from sentinel import collector
    monkeypatch.setattr(ag.procs, "poll", lambda: [])
    monkeypatch.setattr(collector, "window_titles", lambda: [])
    monkeypatch.setattr(collector, "clipboard_fingerprint", lambda: None)
    monkeypatch.setattr(ag.downloads, "tick", lambda now: None)
    clock = {"t": ag._hook_next - 60}
    monkeypatch.setattr(main_mod.time, "time", lambda: clock["t"])
    real_tick()
    assert len(ag.seen) == 1
    clock["t"] += 120
    real_tick()
    assert len(ag.seen) == 2
    real_tick()
    assert len(ag.seen) == 2


def test_a_fresh_agent_does_not_post_from_tick(make_agent, monkeypatch):
    """Registration starts in run(); constructing an Agent and ticking (as other tests do) sends nothing."""
    make, main_mod = make_agent
    ag = make(lambda req: httpx.Response(200, json={"ok": True}))
    from sentinel import collector
    monkeypatch.setattr(ag.procs, "poll", lambda: [])
    monkeypatch.setattr(collector, "window_titles", lambda: [])
    monkeypatch.setattr(collector, "clipboard_fingerprint", lambda: None)
    monkeypatch.setattr(ag.downloads, "tick", lambda now: None)
    ag.tick()
    assert ag.seen == []
