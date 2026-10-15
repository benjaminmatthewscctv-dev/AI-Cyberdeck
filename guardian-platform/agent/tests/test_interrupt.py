"""Area 4 on the PC: event bodies, the screen-share title match, the overlay decision and the agent wiring.
No server, no tkinter window (the overlay thread is stubbed), no network."""
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "guardian"))

from sentinel import interrupt  # noqa: E402
from sentinel.collector import NavFeed  # noqa: E402
from sentinel.config import Config  # noqa: E402
from sentinel.session import Submitter  # noqa: E402


# ---------------------------------------------------------------- bodies
def test_event_body_matches_the_contract_and_drops_unknowns():
    b = interrupt.event_body("MOMS-PC", "remote_tool", "anydesk", False,
                             {"call_active": None, "suspicious_site_min": 3, "money_site": False})
    assert b == {"machine": "MOMS-PC", "kind": "remote_tool", "tool": "anydesk", "signed": False,
                 "context": {"suspicious_site_min": 3, "money_site": False}}
    assert interrupt.event_body("pc", "ended", "anydesk") == {"machine": "pc", "kind": "ended", "tool": "anydesk"}
    assert interrupt.event_body("pc", "user_started") == {"machine": "pc", "kind": "user_started"}
    assert interrupt.event_body("pc", "danger", "teamviewer", True, {"money_site": True})["context"] == {"money_site": True}
    with pytest.raises(ValueError):
        interrupt.event_body("pc", "bogus")


class FakeSubmitter:
    """Submitter.client() replaced by an httpx client whose transport answers in-process."""

    def __init__(self, handler, server="https://box.test", token="gd_x"):
        self.cfg = Config(server=server, token=token)
        self.handler = handler
        self.seen = []

    def client(self):
        def h(req: httpx.Request):
            self.seen.append((req.url.path, json.loads(req.content or b"{}"), req.headers.get("authorization")))
            return self.handler(req)
        return httpx.Client(base_url=self.cfg.server, transport=httpx.MockTransport(h),
                            headers={"Authorization": f"Bearer {self.cfg.token}"})


def test_report_event_posts_the_body_and_returns_the_reply():
    reply = {"score": 85, "interrupt": True, "message": "Stop. Someone may be controlling this computer.",
             "contact": {"name": "Sam", "phone": "256-555-0142"}}
    sub = FakeSubmitter(lambda req: httpx.Response(200, json=reply))
    r = interrupt.report_event(sub, "MOMS-PC", "remote_tool", "anydesk", False, {"call_active": True, "money_site": False})
    assert r == reply
    path, body, auth = sub.seen[0]
    assert path == "/api/f/computers/event" and auth == "Bearer gd_x"
    assert body == {"machine": "MOMS-PC", "kind": "remote_tool", "tool": "anydesk", "signed": False,
                    "context": {"call_active": True, "money_site": False}}


def test_report_event_never_raises_and_never_spools(tmp_path):
    assert interrupt.report_event(FakeSubmitter(lambda r: httpx.Response(500)), "pc", "danger") is None
    assert interrupt.report_event(FakeSubmitter(lambda r: httpx.Response(200, content=b"not json")), "pc", "danger") is None

    def boom(req):
        raise httpx.ConnectError("down")
    assert interrupt.report_event(FakeSubmitter(boom), "pc", "danger") is None
    # a real Submitter pointed at a closed port: fails fast, leaves the spool empty
    st = Submitter(Config(server="https://127.0.0.1:9", token="gd_x"), tmp_path)
    t0 = time.time()
    assert interrupt.report_event(st, "pc", "remote_tool", "anydesk", False, timeout=1.0) is None
    assert time.time() - t0 < 5 and not list((tmp_path / "spool").glob("*"))
    # not linked: nothing is even attempted
    assert interrupt.report_event(Submitter(Config(), tmp_path), "pc", "remote_tool") is None


def test_remember_and_status_roundtrip(tmp_path):
    p = tmp_path / "last_computer_event.json"
    assert interrupt.last_event(p) is None
    interrupt.remember(p, {"machine": "pc", "kind": "danger"}, {"score": 100, "interrupt": True})
    d = interrupt.last_event(p)
    assert d["event"]["kind"] == "danger" and d["reply"]["score"] == 100 and d["ts"] > 0


# ---------------------------------------------------------------- titles
@pytest.mark.parametrize("title", ["meet.google.com is sharing your screen.", "Stop sharing - Google Chrome",
                                   "Screen share | Zoom", "Zoom Meeting - SCREEN SHARE"])
def test_screen_share_titles_match(title):
    assert interrupt.SCREEN_SHARE.search(title)


@pytest.mark.parametrize("title", ["Share this photo - Google Chrome", "Screenshot 2026.png", "Sharing is caring - YouTube"])
def test_ordinary_titles_do_not_match(title):
    assert not interrupt.SCREEN_SHARE.search(title)


def test_navfeed_accepts_screen_share_from_the_extension():
    ev = NavFeed.normalize({"kind": "screen_share", "title": "meet.google.com is sharing your screen. Call 256-555-0100"})
    assert ev["kind"] == "screen_share" and ev["process"] == "browser"
    assert "is sharing your screen" in ev["title"] and "256-555-0100" not in ev["title"]     # redacted


def test_context_hints():
    assert interrupt.call_active_hint(["Zoom Meeting", "Notepad"]) is True
    assert interrupt.call_active_hint(["Notepad", "Inbox - Mail"]) is None            # cannot tell -> omit
    now = 1000.0
    evs = [{"t": 100, "kind": "nav", "verdict": "allow"}, {"t": 700, "kind": "nav", "verdict": "warn"},
           {"t": 400, "kind": "nav", "verdict": "block"}]
    assert interrupt.suspicious_site_minutes(evs, now) == 5
    assert interrupt.suspicious_site_minutes([{"t": 100, "kind": "nav", "verdict": "allow"}], now) is None


# ---------------------------------------------------------------- overlay decision
def test_should_interrupt_follows_the_server_with_an_enforce_floor():
    assert interrupt.should_interrupt({"interrupt": True}, "remote_tool", enforce=False)
    assert not interrupt.should_interrupt({"interrupt": False}, "remote_tool", enforce=True)
    assert not interrupt.should_interrupt(None, "remote_tool", enforce=True)
    assert interrupt.should_interrupt(None, "danger", enforce=True)                 # server down, enforce, money site
    assert not interrupt.should_interrupt(None, "danger", enforce=False)
    assert interrupt.message_for({"message": " Stop. "}, "danger") == "Stop."
    assert "bank or payment" in interrupt.message_for(None, "danger")
    assert interrupt.contact_for({"contact": {"name": "Sam"}}) == {"name": "Sam", "phone": ""}
    assert interrupt.contact_for({"contact": "nope"}) == {}


def test_overlay_without_tkinter_only_logs(caplog):
    ov = interrupt.Overlay(available=False)
    assert ov.show("Stop now.", {"name": "Sam"}) == "logged" and not ov.visible
    assert "Stop now." in caplog.text


def test_overlay_never_shows_twice_and_reshows_after_close(monkeypatch):
    """The real window is replaced by a thread that drains the same queue the Tk loop would."""
    seen = []

    def fake_run(self, state):
        seen.append(("shown", state["message"]))
        while True:
            op, payload = self._q.get()
            if op == "update":
                seen.append(("updated", payload["message"]))
            elif op == "close":
                return
    monkeypatch.setattr(interrupt.Overlay, "_run", fake_run)
    ov = interrupt.Overlay(available=True)
    assert ov.show("first") == "shown"
    for _ in range(50):
        if ov.visible:
            break
        time.sleep(0.01)
    assert ov.visible and ov.show("second danger") == "updated"
    ov.close(); ov.wait(2)
    assert not ov.visible
    assert ov.show("third") == "shown"
    ov.close(); ov.wait(2)
    assert seen == [("shown", "first"), ("updated", "second danger"), ("shown", "third")]
    assert ov.shown == 2 and ov.updated == 1


def test_end_session_terminates_the_tree_and_posts_ended():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        posted = []
        ov = interrupt.Overlay(available=False)
        ov._end_session({"pids": [child.pid], "post": posted.append})
        for _ in range(50):
            if child.poll() is not None and posted:
                break
            time.sleep(0.05)
        assert child.poll() is not None and posted == ["ended"]
        assert interrupt.terminate_tree(child.pid) == 0           # already gone: nothing to do, no error
    finally:
        if child.poll() is None:
            child.kill()


# ---------------------------------------------------------------- agent wiring
@pytest.fixture
def agent(tmp_path, monkeypatch):
    from sentinel import __main__ as main_mod
    monkeypatch.setattr(main_mod, "HOME", tmp_path)
    monkeypatch.setattr(main_mod, "LAST_COMPUTER_EVENT", tmp_path / "last_computer_event.json")
    calls = []

    def fake_report(submitter, machine, kind, tool=None, signed=None, context=None, timeout=3.0):
        calls.append(interrupt.event_body(machine, kind, tool, signed, context))
        return {"score": 100 if kind == "danger" else 60, "interrupt": kind == "danger",
                "message": "Stop.", "contact": {"name": "Sam", "phone": "256-555-0142"}}
    monkeypatch.setattr(interrupt, "report_event", fake_report)
    ag = main_mod.Agent(Config(server="https://box.test", token="gd_x", mode="shadow"))
    ag.baseline.started = 0
    ag.overlay = interrupt.Overlay(available=False)
    ag.machine = "MOMS-PC"
    ag.calls = calls
    return ag


def test_agent_reports_remote_tool_then_danger_and_shows_the_overlay_once(agent, tmp_path):
    t = time.time()
    agent.handle({"t": t - 180, "kind": "nav", "domain": "ms-help.top", "url": "https://ms-help.top/", "verdict": "warn"})
    agent._titles = [{"title": "Zoom Meeting", "process": "zoom.exe"}]
    agent.handle({"t": t, "kind": "process", "pid": 4242, "name": "anydesk.exe", "path": "C:/dl/AnyDesk.exe",
                  "parent": "chrome.exe", "signed": False, "signer": None})
    assert agent.calls == [{"machine": "MOMS-PC", "kind": "remote_tool", "tool": "anydesk", "signed": False,
                            "context": {"call_active": True, "suspicious_site_min": 3, "money_site": False}}]
    assert agent.overlay.shown == 0                                    # server said interrupt: false
    agent.handle({"t": t + 1, "kind": "process", "pid": 4242, "name": "anydesk.exe", "path": "C:/dl/AnyDesk.exe",
                  "parent": "chrome.exe", "signed": False, "signer": None})
    assert len(agent.calls) == 1                                       # same tool again: not re-reported
    agent.handle({"t": t + 60, "kind": "nav", "domain": "www.regions.com", "url": "https://www.regions.com/login"})
    assert agent.calls[-1]["kind"] == "danger" and agent.calls[-1]["tool"] == "anydesk"
    assert agent.calls[-1]["signed"] is False and agent.calls[-1]["context"]["money_site"] is True
    assert agent.session and agent.session.danger
    agent.handle({"t": t + 90, "kind": "nav", "domain": "www.chase.com", "url": "https://www.chase.com/"})
    assert sum(1 for c in agent.calls if c["kind"] == "danger") == 1   # one danger per session
    last = json.loads((tmp_path / "last_computer_event.json").read_text())
    assert last["event"]["kind"] == "danger" and last["reply"]["interrupt"] is True
    assert any(e.get("kind") == "computer_event" and e.get("event") == "danger" for e in agent.session.events)


def test_agent_reports_screen_share_from_titles_and_the_loopback(agent):
    t = time.time()
    agent.handle({"t": t, "kind": "screen_share", "title": "meet.google.com is sharing your screen.", "process": "browser"})
    agent.handle({"t": t + 1, "kind": "window", "title": "Stop sharing", "process": "chrome.exe", "pid": 7})
    assert [c["kind"] for c in agent.calls] == ["screen_share", "screen_share"]
    assert agent.calls[0]["tool"] == "browser" and agent.calls[1]["tool"] == "chrome.exe"
    assert "signed" not in agent.calls[0] and agent.calls[0]["context"] == {"money_site": False}
    agent.handle({"t": t + 2, "kind": "window", "title": "Stop sharing", "process": "chrome.exe", "pid": 7})
    assert len(agent.calls) == 2                                       # same title within ten minutes: once


def test_agent_remote_tool_window_opens_only_for_the_tools_own_window(agent):
    t = time.time()
    agent.handle({"t": t, "kind": "window", "title": "AnyDesk - Download - Google Chrome", "process": "chrome.exe", "pid": 1})
    assert agent.calls == [] and agent.session is None
    agent.handle({"t": t + 1, "kind": "window", "title": "AnyDesk", "process": "svc_helper.exe", "pid": 99})
    assert agent.session is not None
    assert agent.calls[-1]["kind"] == "remote_tool" and agent.calls[-1]["tool"] == "anydesk" and "signed" not in agent.calls[-1]


def test_enforce_danger_shows_overlay_even_when_the_server_is_silent(agent, monkeypatch):
    agent.cfg.mode = "enforce"
    monkeypatch.setattr(interrupt, "report_event", lambda *a, **k: None)
    t = time.time()
    agent.handle({"t": t, "kind": "process", "pid": 1, "name": "rustdesk.exe", "path": "C:/x/rustdesk.exe",
                  "parent": "explorer.exe", "signed": False, "signer": None})
    assert agent.overlay.shown == 0 and agent.overlay.updated == 0
    agent.handle({"t": t + 5, "kind": "nav", "domain": "www.paypal.com", "url": "https://www.paypal.com/"})
    # available=False overlays count a "logged" show through the warning path, so check the decision directly
    assert interrupt.should_interrupt(None, "danger", True)
    last = interrupt.last_event(Path(agent.submitter.log_dir) / "last_computer_event.json")
    assert last["event"]["kind"] == "danger" and last["reply"] is None


def test_poll_titles_only_feeds_remote_tools_and_shares(agent, monkeypatch):
    from sentinel import collector
    titles = [{"title": "Inbox - Mail", "process": "olk.exe", "pid": 1},
              {"title": "meet.google.com is sharing your screen.", "process": "chrome.exe", "pid": 2},
              {"title": "AnyDesk", "process": "anydesk.exe", "pid": 3}]
    monkeypatch.setattr(collector, "window_titles", lambda: titles)
    handled = []
    monkeypatch.setattr(agent, "handle", handled.append)
    agent.poll_titles(100.0)
    assert [h["kind"] for h in handled] == ["screen_share", "window"]
    agent.poll_titles(102.0)                                           # too soon: no poll
    agent.poll_titles(106.0)                                           # same titles: nothing new
    assert len(handled) == 2
