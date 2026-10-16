"""#13 download guard (PC half) and #14 extension audit. Filesystem via tmp_path, the analysis stubbed,
HTTP via httpx.MockTransport, the window stubbed (available=False logs instead of drawing)."""
import json
import os
import sys
import time
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "guardian"))

from sentinel import downloads, extensions, interrupt  # noqa: E402
from sentinel.collector import NavFeed  # noqa: E402
from sentinel.config import Config  # noqa: E402


class FakeSubmitter:
    def __init__(self, routes: dict, server="https://box.test", token="gd_x"):
        self.cfg = Config(server=server, token=token)
        self.routes, self.seen = routes, []

    def client(self):
        def h(req: httpx.Request):
            body = json.loads(req.content or b"{}")
            self.seen.append((req.url.path, body))
            for suffix, reply in self.routes.items():
                if req.url.path.endswith(suffix):
                    return httpx.Response(200, json=reply(body) if callable(reply) else reply)
            return httpx.Response(404)
        return httpx.Client(base_url=self.cfg.server, transport=httpx.MockTransport(h),
                            headers={"Authorization": f"Bearer {self.cfg.token}"})


ANALYSIS = {"name": "setup.exe", "size": 12, "sha256": "ab" * 32, "kind": "exe", "claimed": "exe", "score": 45, "verdict": "caution",
            "findings": [{"what": "Not signed", "detail": "No valid publisher signature.", "weight": 30},
                         {"what": "Antivirus", "detail": "Windows Defender found nothing.", "weight": -5},
                         {"what": "Downloads more files", "detail": "It can fetch more programs.", "weight": 15}],
            "advice": "Only keep it if you expected it.", "expected_hosts": ["dl.example.com"], "ips": [], "hard": False}


def stub_analyze(path, name, origin_url):
    assert Path(path).is_file()
    return {**ANALYSIS, "name": name, "origin_seen": origin_url}


def make_guard(tmp_path, sub, **kw):
    folder = tmp_path / "Downloads"
    folder.mkdir(exist_ok=True)
    hosts = downloads.HostCache(resolve_host=lambda h: {"cdn.example.com": ["93.184.216.34"]}.get(h, []),
                                reverse=lambda ip: {"151.101.1.69": "vps-9.badhost.example"}.get(ip))
    kw.setdefault("outbound", lambda pid: {500: ["93.184.216.34", "10.0.0.3", "151.101.1.69"], 501: ["93.184.216.34"]}.get(pid, []))
    kw.setdefault("parent_chain", lambda pid: {501: [500, 4], 777: [1]}.get(pid, []))
    kw.setdefault("pid_alive", lambda pid: True)
    kw.setdefault("analyze", stub_analyze)
    g = downloads.DownloadGuard(sub, "MOMS-PC", home=tmp_path / "home", folder=folder,
                                window=downloads.DecisionWindow(available=False), hosts=hosts, threaded=False, **kw)
    return g, folder


# ---------------------------------------------------------------- bodies and the feed
def test_scan_body_is_the_analysis_plus_machine_and_origin():
    b = downloads.scan_body(ANALYSIS, "MOMS-PC", "https://dl.example.com")
    assert b["machine"] == "MOMS-PC" and b["origin_url"] == "https://dl.example.com"
    assert b["sha256"] == ANALYSIS["sha256"] and b["findings"] == ANALYSIS["findings"] and b["verdict"] == "caution"
    assert "origin_url" not in downloads.scan_body(ANALYSIS, "pc")


def test_navfeed_download_keeps_the_origin_host_only():
    ev = NavFeed.normalize({"kind": "download", "name": "setup.exe", "url": "https://Dl.Example.com/get/setup.exe?token=secret#x"})
    assert ev["name"] == "setup.exe" and ev["origin"] == "https://dl.example.com"
    assert "origin" not in NavFeed.normalize({"kind": "download", "name": "a.pdf"})
    assert "origin" not in NavFeed.normalize({"kind": "download", "name": "a.pdf", "url": "blob:nope"})


def test_navfeed_extensions_event_is_bounded():
    ev = NavFeed.normalize({"kind": "extensions", "event": "installed",
                            "items": [{"id": "abc", "name": "X" * 200, "perms": ["<all_urls>", 5], "installType": "sideload", "enabled": True}, "junk"]})
    assert ev["kind"] == "extensions" and ev["event"] == "installed" and len(ev["items"]) == 1
    assert len(ev["items"][0]["name"]) == 80 and ev["items"][0]["perms"] == ["<all_urls>", "5"]


# ---------------------------------------------------------------- finish detection
def test_pending_waits_for_the_partial_file_and_a_stable_size(tmp_path):
    folder = tmp_path
    p = downloads.Pending("setup.exe", "", 0.0)
    (folder / "setup.exe.crdownload").write_bytes(b"half")
    assert p.finished(folder, 1.0) is None                       # Chrome still writing
    (folder / "setup.exe.crdownload").unlink()
    (folder / "setup.exe").write_bytes(b"hello world!")
    assert p.finished(folder, 2.0) is None                       # first sighting: remember the size
    assert p.finished(folder, 3.0) is None                       # not stable for 2 s yet
    assert p.finished(folder, 4.1) == folder / "setup.exe"
    (folder / "setup.exe").write_bytes(b"hello world! and more")
    assert p.finished(folder, 4.2) is None                       # grew: start the clock again
    assert p.finished(folder, 6.5) == folder / "setup.exe"
    # a name clash -> the browser wrote "setup (1).exe"
    q = downloads.Pending("other.exe", "", 0.0)
    (folder / "other (1).exe").write_bytes(b"x")
    assert q.finished(folder, 1.0) is None and q.finished(folder, 3.5) == folder / "other (1).exe"
    assert downloads.Pending("missing.exe", "", 0.0).finished(folder, 9.0) is None


# ---------------------------------------------------------------- the whole flow
def test_keep_flow_quarantines_posts_scan_and_decision_then_watches(tmp_path):
    sub = FakeSubmitter({"/downloads/scan": {"id": 7, "verdict": "caution", "advice": "Keep it only if you expected it."},
                         "/7/decision": {"ok": True}, "/7/observed": lambda b: {"flagged_hosts": [h for h in b["hosts"] if "badhost" in h]},
                         "/7/final": {"ok": True}})
    g, folder = make_guard(tmp_path, sub)
    t = 1000.0
    g.note_download({"t": t, "kind": "download", "name": "setup.exe", "origin": "https://dl.example.com"})
    g.note_download({"t": t, "kind": "download", "name": "../evil.exe"})       # never a path
    assert [p.name for p in g.pending] == ["setup.exe"]
    (folder / "setup.exe.crdownload").write_bytes(b"part")
    g.tick(t + 1)
    (folder / "setup.exe.crdownload").unlink()
    (folder / "setup.exe").write_bytes(b"hello world!")
    g.tick(t + 2); g.tick(t + 3)
    assert not sub.seen and not g.scans                          # not stable yet
    g.tick(t + 5)
    assert not g.pending and len(g.scans) == 1
    scan = next(iter(g.scans.values()))
    assert not (folder / "setup.exe").exists() and scan.qpath.is_file()
    assert scan.qpath.parent.parent == tmp_path / "home" / "quarantine"
    path, body = sub.seen[0]
    assert path == "/api/f/downloads/scan"
    assert body["machine"] == "MOMS-PC" and body["origin_url"] == "https://dl.example.com" and body["name"] == "setup.exe"
    assert body["sha256"] == ANALYSIS["sha256"] and body["verdict"] == "caution" and body["origin_seen"] == "https://dl.example.com"
    assert scan.server_id == 7
    win = g.window.logged[0]
    assert win["headline"] == "Be careful with this download" and win["colour"] == downloads.COLOUR["caution"]
    assert win["lines"][0] == "File: setup.exe" and win["lines"][1].startswith("Not signed:")
    assert all("Defender found nothing" not in l for l in win["lines"])     # only findings that count against it
    assert win["advice"] == "Keep it only if you expected it." and [k for _, k in win["buttons"]] == ["keep", "delete"]

    # Keep -> released back to Downloads, decision posted, the first-day watch starts
    g.decide(scan.local_id, "keep")
    assert (folder / "setup.exe").is_file() and not scan.qpath.exists()
    assert sub.seen[1] == ("/api/f/downloads/7/decision", {"decision": "keep"})
    assert len(g.watches) == 1 and g.watches[0].server_id == 7 and g.watches[0].until > time.time() + 23 * 3600
    assert g.decide(scan.local_id, "delete") is None             # decided once
    saved = json.loads((tmp_path / "home" / "download_watch.json").read_text())
    assert saved[0]["server_id"] == 7 and saved[0]["name"] == "setup.exe"

    # the kept program runs, spawns a child; connections resolve to names and go to /observed
    g.note_nav("cdn.example.com")
    g.note_process({"pid": 500, "path": str(folder / "SETUP.EXE") if os.name == "nt" else str(folder / "setup.exe")})
    g.note_process({"pid": 501, "path": "C:/Temp/payload.exe"})     # child of 500 via the parent chain
    g.note_process({"pid": 777, "path": "C:/Windows/notepad.exe"})
    assert g.watches[0].pids == {500, 501}
    now = time.time()
    g.tick(now)
    path, body = sub.seen[2]
    assert path == "/api/f/downloads/7/observed" and body == {"hosts": ["badhost.example", "example.com"]}   # 10.0.0.3 never reported
    assert len(g.window.logged) == 2
    win = g.window.logged[1]
    assert "talking to a server it never mentioned" in win["headline"] and "badhost.example" in win["lines"][0]
    assert [k for _, k in win["buttons"]] == ["keep", "uninstall"]
    g.tick(now + 11)
    assert len(sub.seen) == 3                                    # same hosts: nothing new to report

    # Remove -> /final uninstall, the file is gone, the watch ends
    g.final(g.watches[0], "uninstall")
    assert sub.seen[3] == ("/api/f/downloads/7/final", {"decision": "uninstall"})
    assert not (folder / "setup.exe").exists()
    g.tick(now + 30)
    assert g.watches == [] and json.loads((tmp_path / "home" / "download_watch.json").read_text()) == []


def test_delete_destroys_the_file_and_posts_delete(tmp_path):
    sub = FakeSubmitter({"/downloads/scan": {"id": 8, "verdict": "danger", "advice": "Delete it."}, "/8/decision": {"ok": True}})
    g, folder = make_guard(tmp_path, sub)
    (folder / "invoice.exe").write_bytes(b"MZ...")
    scan = g.start(folder / "invoice.exe", "https://evil.example")
    assert g.window.logged[0]["headline"] == "This download looks dangerous"      # the server's verdict wins
    assert g.window.logged[0]["colour"] == downloads.COLOUR["danger"]
    g.decide(scan.local_id, "delete")
    assert not scan.qpath.exists() and not scan.qpath.parent.exists() and not (folder / "invoice.exe").exists()
    assert sub.seen[1] == ("/api/f/downloads/8/decision", {"decision": "delete"}) and g.watches == []


def test_server_down_still_quarantines_and_asks(tmp_path):
    def boom(req):
        raise httpx.ConnectError("down")
    sub = FakeSubmitter({})
    sub.client = lambda: httpx.Client(base_url="https://box.test", transport=httpx.MockTransport(boom))
    g, folder = make_guard(tmp_path, sub)
    (folder / "thing.exe").write_bytes(b"MZ")
    scan = g.start(folder / "thing.exe")
    assert scan.reply is None and scan.server_id is None and scan.qpath.is_file()
    assert g.window.logged[0]["headline"] == "Be careful with this download"      # local verdict
    g.decide(scan.local_id, "keep")
    assert (folder / "thing.exe").is_file() and g.watches[0].server_id is None
    g.note_process({"pid": 500, "path": str(folder / "thing.exe")})
    g.tick(time.time() + 20)                                     # observed hosts are logged, nothing is posted
    assert len(g.window.logged) == 1


def test_unlinked_sentinel_posts_nothing(tmp_path):
    sub = FakeSubmitter({}, server="", token="")
    g, folder = make_guard(tmp_path, sub)
    (folder / "a.zip").write_bytes(b"PK\x03\x04")
    g.start(folder / "a.zip")
    assert sub.seen == [] and len(g.window.logged) == 1


def test_analysis_failure_falls_back_to_caution(tmp_path):
    def broken(path, name, origin_url):
        raise RuntimeError("defender exploded")
    g, folder = make_guard(tmp_path, FakeSubmitter({"/downloads/scan": {"id": 1, "verdict": "caution"}}), analyze=broken)
    (folder / "x.exe").write_bytes(b"MZ")
    scan = g.start(folder / "x.exe")
    assert scan.analysis["verdict"] == "caution" and scan.qpath.is_file()
    assert any("could not be analysed" in l for l in g.window.logged[0]["lines"])


def test_dry_run_copies_the_file_and_posts_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(downloads.filescan, "analyze", lambda path, name=None, origin_url="", **kw: {**ANALYSIS, "name": name})
    src = tmp_path / "original.exe"
    src.write_bytes(b"MZ original")
    win = downloads.DecisionWindow(available=False)
    g = downloads.dry_run(src, machine="pc", window=win)
    assert src.read_bytes() == b"MZ original"                   # never touched
    scan = next(iter(g.scans.values()))
    assert scan.qpath.is_file() and scan.qpath.parent.parent == g.home / "quarantine"
    assert [p for p, _ in g.posted] == ["/api/f/downloads/scan"] and g.posted[0][1]["machine"] == "pc"
    assert win.logged[0]["headline"] == "Be careful with this download"
    g.decide(scan.local_id, "keep")
    assert g.posted[1] == ("/api/f/downloads/dry/decision", {"decision": "keep"}) and g.watches == []
    assert (g.folder / "original.exe").is_file()


def test_watch_survives_a_restart(tmp_path):
    g, folder = make_guard(tmp_path, FakeSubmitter({}))
    (folder / "kept.exe").write_bytes(b"MZ")
    g.watch(9, folder / "kept.exe", "kept.exe")
    g2, _ = make_guard(tmp_path, FakeSubmitter({}))
    assert len(g2.watches) == 1 and g2.watches[0].server_id == 9
    (folder / "kept.exe").unlink()
    g3, _ = make_guard(tmp_path, FakeSubmitter({}))
    assert g3.watches == []                                      # the program is gone: nothing to watch


# ---------------------------------------------------------------- names for addresses
def test_hostcache_prefers_recent_sites_then_reverse_lookup_and_skips_private():
    c = downloads.HostCache(resolve_host=lambda h: {"www.example.com": ["93.184.216.34"]}.get(h, []),
                            reverse=lambda ip: {"151.101.1.69": "ec2-1.compute.amazonaws.com"}.get(ip))
    c.note_nav("www.example.com")
    assert c.name_for("93.184.216.34") == "example.com"
    assert c.name_for("151.101.1.69") == "amazonaws.com"
    assert c.name_for("45.33.32.156") == "45.33.32.156"           # nothing names it: the bare address
    # loopback, private, link-local and the documentation ranges (which Python counts as private) are never reported
    for ip in ("10.1.2.3", "127.0.0.1", "192.168.1.1", "169.254.1.1", "203.0.113.5", "::1", "not-an-ip"):
        assert c.name_for(ip) is None
    assert c.name_for("93.184.216.34") == "example.com"          # cached


def test_resolver_timeout_does_not_hang():
    t0 = time.time()
    assert downloads._with_timeout(lambda a: time.sleep(5), "x", timeout=0.2) is None
    assert time.time() - t0 < 2


# ---------------------------------------------------------------- plain words
def test_plain_findings_and_verdict_text():
    lines = downloads.plain_findings(ANALYSIS)
    assert lines == ["Not signed: No valid publisher signature.", "Downloads more files: It can fetch more programs."]
    clean = {**ANALYSIS, "findings": [{"what": "Antivirus", "detail": "Windows Defender found nothing.", "weight": -5}]}
    assert downloads.plain_findings(clean) == ["Windows Defender found nothing."]
    v, head, _, advice = downloads.verdict_text(ANALYSIS, {"verdict": "safe", "advice": "Fine."})
    assert (v, head, advice) == ("safe", "This download looks fine", "Fine.")
    v, _, _, advice = downloads.verdict_text(ANALYSIS, {"verdict": "weird"})
    assert v == "caution" and advice == ANALYSIS["advice"]
    head, lines, _ = downloads.watch_text("setup.exe", ["a.example", "b.example", "c.example", "d.example", "e.example"])
    assert "setup.exe connected to: a.example, b.example, c.example, d.example and more." == lines[0]


# ---------------------------------------------------------------- #14 extension audit
UBLOCK = {"id": "u1", "name": "uBlock Origin", "perms": ["<all_urls>", "webRequest", "storage"], "installType": "normal", "enabled": True}
SIDELOAD = {"id": "s1", "name": "Free PDF Helper", "perms": ["<all_urls>", "tabs"], "installType": "sideload", "enabled": True}
NATIVE = {"id": "n1", "name": "Support Connector", "perms": ["*://*/*", "nativeMessaging"], "installType": "normal", "enabled": True}
DISABLED = {**NATIVE, "id": "n2", "name": "Old Connector", "enabled": False}
OURS = {"id": "g1", "name": "Security Center", "perms": ["storage", "tabs", "webNavigation", "<all_urls>"], "installType": "development", "enabled": True}


def test_extension_scoring():
    assert not extensions.is_risky(UBLOCK) and extensions.risk_of(UBLOCK)[0] == 3
    assert extensions.is_risky(SIDELOAD) and "browser's own store" in extensions.risk_of(SIDELOAD)[1][-1]
    assert extensions.is_risky(NATIVE) and not extensions.is_risky(DISABLED)
    assert extensions.is_risky(OURS)                              # unpacked + every site: the rule is honest about itself
    assert not extensions.is_risky({"id": "x", "name": "Tiny", "perms": ["storage"], "installType": "development"})


def test_extension_audit_reports_risky_ones_once_a_week(tmp_path):
    calls = []
    audit = extensions.ExtensionAudit(tmp_path / "ext.json", lambda kind, tool: calls.append((kind, tool)))
    now = 1_000_000.0
    ev = {"t": now, "kind": "extensions", "items": [UBLOCK, SIDELOAD, NATIVE, DISABLED]}
    assert audit.handle(ev) == ["Free PDF Helper", "Support Connector"]
    assert calls == [("extension_risky", "Free PDF Helper"), ("extension_risky", "Support Connector")]
    assert audit.handle({**ev, "t": now + 3600}) == []           # same week: quiet
    again = extensions.ExtensionAudit(tmp_path / "ext.json", lambda kind, tool: calls.append((kind, tool)))
    assert again.handle({**ev, "t": now + 2 * 24 * 3600}) == []  # remembered across a restart
    assert again.handle({**ev, "t": now + 8 * 24 * 3600}) == ["Free PDF Helper", "Support Connector"]
    assert "uBlock" not in (tmp_path / "ext.json").read_text()   # benign names are not even written down


def test_extension_risky_is_a_valid_computer_event():
    assert interrupt.event_body("pc", "extension_risky", "Support Connector") == {"machine": "pc", "kind": "extension_risky", "tool": "Support Connector"}
    assert "add-on" in interrupt.message_for(None, "extension_risky")


# ---------------------------------------------------------------- agent wiring
@pytest.fixture
def agent(tmp_path, monkeypatch):
    from sentinel import __main__ as main_mod
    monkeypatch.setattr(main_mod, "HOME", tmp_path)
    monkeypatch.setattr(main_mod, "LAST_COMPUTER_EVENT", tmp_path / "last_computer_event.json")
    calls = []

    def fake_report(submitter, machine, kind, tool=None, signed=None, context=None, timeout=3.0):
        calls.append(interrupt.event_body(machine, kind, tool, signed, context))
        return {"score": 60, "interrupt": kind == "extension_risky", "message": "Remove it.", "contact": {"name": "Sam"}}
    monkeypatch.setattr(interrupt, "report_event", fake_report)
    ag = main_mod.Agent(Config(server="https://box.test", token="gd_x", mode="shadow"))
    ag.baseline.started = 0
    ag.overlay = interrupt.Overlay(available=False)
    ag.calls = calls
    ag.downloads, _ = make_guard(tmp_path, FakeSubmitter({"/downloads/scan": {"id": 3, "verdict": "safe"}, "/3/decision": {"ok": True}}))
    return ag


def test_agent_routes_downloads_navs_processes_and_extensions(agent, tmp_path):
    t = time.time()
    agent.handle({"t": t, "kind": "download", "name": "photo.zip", "origin": "https://files.example.com"})
    assert [p.name for p in agent.downloads.pending] == ["photo.zip"] and agent.downloads.pending[0].origin == "https://files.example.com"
    agent.handle({"t": t, "kind": "nav", "domain": "www.wikipedia.org", "url": "https://www.wikipedia.org/"})
    assert "www.wikipedia.org" in agent.downloads.hosts.recent
    (agent.downloads.folder / "photo.zip").write_bytes(b"PK\x03\x04zip")
    agent.downloads.tick(t + 10); agent.downloads.tick(t + 13)
    scan = next(iter(agent.downloads.scans.values()))
    assert scan.server_id == 3 and agent.downloads.window.logged[0]["headline"] == "This download looks fine"
    assert agent.session is None                                 # an ordinary download is not a scam session
    agent.downloads.decide(scan.local_id, "keep")
    agent.handle({"t": t + 20, "kind": "process", "pid": 500, "name": "photo.zip", "path": str(agent.downloads.folder / "photo.zip"),
                  "parent": "explorer.exe", "signed": None, "signer": None})
    assert agent.downloads.watches[0].pids == {500}
    # #14: risky extensions become computer events; benign ones are never mentioned
    agent.handle({"t": t + 30, "kind": "extensions", "event": "audit", "items": [UBLOCK, NATIVE]})
    assert agent.calls == [{"machine": agent.machine, "kind": "extension_risky", "tool": "Support Connector", "context": {"money_site": False}}]
    assert agent.overlay._state["kind"] == "extension_risky" and agent.session is None
    agent.handle({"t": t + 40, "kind": "extensions", "event": "installed", "items": [NATIVE]})
    assert len(agent.calls) == 1                                 # a week's quiet per extension


def test_cli_has_test_download(agent):
    from sentinel import __main__ as main_mod
    import argparse
    with pytest.raises(SystemExit):
        main_mod.main(["test-download"])                         # the path is required
    assert "test-download" in main_mod.__doc__
